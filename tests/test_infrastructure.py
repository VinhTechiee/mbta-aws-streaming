import unittest

from cfnlint.decode import cfn_yaml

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
        self.assertEqual(self.sam["Rules"], self.console["Rules"])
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
                {"Project": "TheClouders", "Workload": "MBTA"},
            )

    def test_collector_policy_and_scheduler_trust_are_scoped(self):
        resources = self.console["Resources"]
        policy = resources["CollectorRole"]["Properties"]["Policies"][0][
            "PolicyDocument"
        ]
        self.assertEqual(
            {
                action
                for statement in policy["Statement"]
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
