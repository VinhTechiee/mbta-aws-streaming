import unittest

from cfnlint.decode import cfn_yaml

from scripts import verify_deployment_account as guard
from scripts.render_console_template import SOURCE, render


class InfrastructureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = SOURCE.read_text(encoding="utf-8")
        cls.sam = cfn_yaml.loads(source)
        cls.console = render(source)

    def test_console_generation_preserves_shared_resources_parameters_and_outputs(self):
        sam_resources = self.sam["Resources"]
        console_resources = self.console["Resources"]
        self.assertNotIn("Transform", self.console)
        self.assertEqual(sam_resources.keys(), console_resources.keys())
        self.assertEqual(self.sam["Outputs"], self.console["Outputs"])
        self.assertEqual(self.sam["Conditions"], self.console["Conditions"])
        self.assertEqual(self.sam.get("Rules"), self.console.get("Rules"))
        for scope in ("Resources", "Outputs"):
            for item in self.console[scope].values():
                self.assertEqual(item["Condition"], "InTheCloudersProject")
        for name, resource in sam_resources.items():
            if name != "Collector":
                self.assertEqual(console_resources[name], resource, name)
        for name, parameter in self.sam["Parameters"].items():
            self.assertEqual(self.console["Parameters"][name], parameter, name)

        collector = console_resources["Collector"]
        self.assertEqual(collector["Type"], "AWS::Lambda::Function")
        sam_collector = sam_resources["Collector"]["Properties"]
        properties = collector["Properties"]
        self.assertEqual(
            properties["Code"],
            {
                "S3Bucket": {"Ref": "CollectorCodeBucket"},
                "S3Key": {"Ref": "CollectorCodeKey"},
            },
        )
        self.assertEqual(
            {tag["Key"]: tag["Value"] for tag in properties["Tags"]},
            sam_collector["Tags"],
        )
        for key in sam_collector.keys() - {"CodeUri", "Tags"}:
            self.assertEqual(properties[key], sam_collector[key], key)

    def test_scheduler_and_async_lambda_retries_are_explicit(self):
        resources = self.console["Resources"]
        schedule = resources["Schedule"]
        target = schedule["Properties"]["Target"]
        retry_limits = {"MaximumRetryAttempts": 0, "MaximumEventAgeInSeconds": 60}
        self.assertEqual(
            self.console["Parameters"]["ScheduleState"]["Default"], "DISABLED"
        )
        self.assertEqual(schedule["Properties"]["State"], {"Ref": "ScheduleState"})
        self.assertEqual(
            schedule["Properties"]["GroupName"], {"Ref": "CollectorScheduleGroup"}
        )
        self.assertEqual(schedule["DependsOn"], "CollectorEventInvokeConfig")
        self.assertEqual(target["RetryPolicy"], retry_limits)
        self.assertEqual(
            resources["CollectorEventInvokeConfig"]["Properties"],
            {
                "FunctionName": {"Ref": "Collector"},
                "Qualifier": "$LATEST",
                **retry_limits,
            },
        )
        self.assertEqual(
            resources["Stream"]["Properties"]["StreamModeDetails"],
            {"StreamMode": "PROVISIONED"},
        )
        self.assertEqual(resources["Stream"]["Properties"]["ShardCount"], 1)
        self.assertEqual(resources["CollectorLogs"]["Properties"]["RetentionInDays"], 7)
        for logical_id, property_name, physical_name in (
            (
                "RawBucket",
                "BucketName",
                "${AWS::StackName}-${AWS::AccountId}-${AWS::Region}-raw",
            ),
            ("Stream", "Name", "${AWS::StackName}-vehicles"),
            ("CollectorRole", "RoleName", "${AWS::StackName}-collector-role"),
            ("SchedulerRole", "RoleName", "${AWS::StackName}-scheduler-role"),
        ):
            self.assertEqual(
                resources[logical_id]["Properties"][property_name],
                {"Fn::Sub": physical_name},
            )
        for logical_id in (
            "RawBucket",
            "Stream",
            "Collector",
            "CollectorLogs",
            "CollectorScheduleGroup",
            "CollectorRole",
            "SchedulerRole",
        ):
            tags = resources[logical_id]["Properties"]["Tags"]
            self.assertEqual(
                {tag["Key"]: tag["Value"] for tag in tags},
                {"Project": "TheCloudersMBTA", "Environment": "dev"},
            )

    def test_collector_policy_and_scheduler_trust_are_scoped(self):
        resources = self.console["Resources"]
        policy = resources["CollectorRole"]["Properties"]["Policies"][0][
            "PolicyDocument"
        ]
        conditional = [
            statement["Fn::If"]
            for statement in policy["Statement"]
            if "Fn::If" in statement
        ]
        # Parameter Store access exists only when an API key path is configured.
        self.assertEqual(len(conditional), 1)
        condition, ssm_statement, absent = conditional[0]
        self.assertEqual(condition, "HasApiKey")
        self.assertEqual(absent, {"Ref": "AWS::NoValue"})
        self.assertEqual(ssm_statement["Action"], "ssm:GetParameter")
        self.assertEqual(
            self.console["Conditions"]["HasApiKey"],
            {"Fn::Not": [{"Fn::Equals": [{"Ref": "ApiKeyParameter"}, ""]}]},
        )
        statements = [
            ssm_statement if "Fn::If" in statement else statement
            for statement in policy["Statement"]
        ]
        self.assertEqual(
            {
                action
                for statement in statements
                for action in (
                    [statement["Action"]]
                    if isinstance(statement["Action"], str)
                    else statement["Action"]
                )
            },
            {
                "s3:PutObject",
                "kinesis:PutRecords",
                "ssm:GetParameter",
                "logs:CreateLogStream",
                "logs:PutLogEvents",
            },
        )
        self.assertIn(
            {
                "Effect": "Allow",
                "Action": "s3:PutObject",
                "Resource": {"Fn::Sub": "${RawBucket.Arn}/raw/vehicle/*"},
            },
            policy["Statement"],
        )
        scheduler_role = resources["SchedulerRole"]["Properties"]
        self.assertEqual(scheduler_role["Path"], "/theclouders/mbta/")
        self.assertEqual(
            resources["CollectorRole"]["Properties"]["Path"], "/theclouders/mbta/"
        )
        trust = scheduler_role["AssumeRolePolicyDocument"]["Statement"][0]
        self.assertEqual(
            trust["Condition"],
            {
                "StringEquals": {"aws:SourceAccount": {"Ref": "AWS::AccountId"}},
                "ArnEquals": {
                    "aws:SourceArn": {"Fn::GetAtt": ["CollectorScheduleGroup", "Arn"]}
                },
            },
        )
        bucket = resources["RawBucket"]["Properties"]
        self.assertTrue(all(bucket["PublicAccessBlockConfiguration"].values()))
        self.assertEqual(bucket["VersioningConfiguration"], {"Status": "Enabled"})
        tls = resources["RawBucketPolicy"]["Properties"]["PolicyDocument"]["Statement"][
            0
        ]
        self.assertEqual(
            (tls["Effect"], tls["Condition"]),
            ("Deny", {"Bool": {"aws:SecureTransport": "false"}}),
        )


class MonitoringTemplateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = SOURCE.parent / "monitoring" / "monitoring.yaml"
        cls.template = cfn_yaml.loads(path.read_text(encoding="utf-8"))

    def test_names_stay_in_the_stack_namespace_and_email_is_optional(self):
        resources = self.template["Resources"]
        self.assertEqual(list(guard.namespace_violations(resources)), [])
        self.assertEqual(self.template["Parameters"]["AlertEmail"]["Default"], "")
        self.assertEqual(resources["AlertSubscription"]["Condition"], "HasAlertEmail")
        topic_tags = resources["AlertTopic"]["Properties"]["Tags"]
        self.assertEqual(
            {tag["Key"]: tag["Value"] for tag in topic_tags},
            {"Project": "TheCloudersMBTA", "Environment": "dev"},
        )

    def test_alarms_watch_collection_failures_lag_and_dlq(self):
        alarms = {
            name: resource["Properties"]
            for name, resource in self.template["Resources"].items()
            if resource["Type"] == "AWS::CloudWatch::Alarm"
        }
        watched = {
            (alarm["Namespace"], alarm["MetricName"]) for alarm in alarms.values()
        }
        self.assertEqual(
            watched,
            {
                ("TheCloudersMBTA/Collector", "CollectionSucceeded"),
                ("AWS/Lambda", "Errors"),
                ("TheCloudersMBTA/Processor", "RecordsFailed"),
                ("AWS/Lambda", "IteratorAge"),
                ("AWS/SQS", "ApproximateNumberOfMessagesVisible"),
            },
        )
        stopped = alarms["CollectorNotCollectingAlarm"]
        self.assertEqual(stopped["TreatMissingData"], "breaching")
        self.assertEqual(stopped["ComparisonOperator"], "LessThanThreshold")
        for alarm in alarms.values():
            self.assertEqual(alarm["AlarmActions"], [{"Ref": "AlertTopic"}])
