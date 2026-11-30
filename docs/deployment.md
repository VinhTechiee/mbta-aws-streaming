# TheClouders MBTA deployment in Sydney

## Readiness

The collector is ready for local packaging and Member 2 contract testing. Cloud deployment is on hold until the dedicated TheClouders project exists, its account ID is confirmed, and the operator approves resource creation. The current `mbta-aws` profile resolves to the protected ThinkAlpha account.

| Check | Result |
| --- | --- |
| STS `GetCallerIdentity` | Read-only check on 30 November 2026 verified that `mbta-aws` still resolves to ThinkAlpha. |
| Kinesis `ListStreams` | User-verified in Sydney on 30 November 2026 after the Paid Plan upgrade. The read succeeded after the earlier explicit SCP denial. |
| Kinesis `CreateStream`, tagging, and runtime writes | Unverified. Review each required action for the intended role in the dedicated account after approval. |
| TheClouders project account, bootstrap resources, and stream | Pending account confirmation and approval. |

Treat the ThinkAlpha account and its resources as protected. `ListStreams` and `CreateStream` are distinct Kinesis actions. [Kinesis service authorization](https://docs.aws.amazon.com/service-authorization/latest/reference/list_kinesis.html)

The local SAM build, rendered CloudFormation template, and collector ZIP are ready. The original 42 tests and five Task 05 regression tests pass. The deployment account pin is parked at `UNCONFIRMED`. See the [live MBTA measurements](mbta_live_capture.md) and [Member 2 handover](member2_handover.md).

## Ownership and IAM

Use the following names and the tags `Project=TheClouders` and `Workload=MBTA` on stacks and taggable resources. The same-account service roles in the template use IAM path `/theclouders/mbta/`.

| Component | Dedicated name |
| --- | --- |
| Collector CloudFormation stack | `theclouders-mbta-dev` |
| Raw archive | `theclouders-mbta-dev-<account-id>-ap-southeast-2-raw` |
| Stream, Scheduler group and schedule | `theclouders-mbta-dev-vehicles` |
| Lambda and log group | `theclouders-mbta-dev-collector` and `/aws/lambda/theclouders-mbta-dev-collector` |
| Lambda and Scheduler roles | `theclouders-mbta-dev-collector-role` and `theclouders-mbta-dev-scheduler-role` |
| Parameter Store SecureString | `/theclouders/mbta/api-key` |
| Proposed bootstrap stack and SAM artifact bucket | `theclouders-mbta-bootstrap` and `theclouders-mbta-<account-id>-ap-southeast-2-artifacts` |
| Proposed CloudFormation execution and programmatic deployer roles | `theclouders-mbta-dev-cfn-role` and `theclouders-mbta-dev-deployer-role` under the same IAM path |
| Proposed Member 2 stack, consumer role and table namespace | `theclouders-mbta-m2-dev`, `theclouders-mbta-m2-dev-consumer-role`, and `theclouders-mbta-m2-dev-*` |

- **Project isolation.** AWS New Experience assigns one account to each project. Confirm the dedicated TheClouders project and its account ID in AWS Settings before provisioning. Project creation requires separate approval. [AWS project accounts](https://docs.aws.amazon.com/accounts/latest/reference/create-project.html)
- **Programmatic isolation.** New Experience supports custom IAM roles and IAM users for programmatic access. Use short-lived role sessions for deployment and dedicated service roles for CloudFormation, Lambda, Scheduler, and M2. AWS manages human console roles and provides project members with administrator access. Keep the managed human roles and Role Manager settings intact. [New Experience access management](https://docs.aws.amazon.com/accounts/latest/reference/sign-up-for-aws.html) · [IAM role manager](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_create_role-manager.html)
- **Deployment permissions.** Scope the deployer to the collector stack, the SAM artifact prefix, and `iam:PassRole` for the exact CloudFormation role, conditioned on `iam:PassedToService=cloudformation.amazonaws.com`. Scope the CloudFormation role's provisioning and tagging actions to these resources where supported. Limit its `iam:PassRole` to the exact Lambda and Scheduler roles and their services. Where resource-level permissions are unavailable, review the supported request conditions for the action. Restrict access to operate the stack since CloudFormation reuses its associated role on later operations. [CloudFormation service role](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/using-iam-servicerole.html) · [IAM PassRole](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_use_passrole.html)
- **Runtime permissions.** The collector archives to `raw/vehicle/`, publishes to its stream, reads its own SecureString, and writes to its own log group. Scheduler trust is scoped to its group and account, and its role can invoke only the collector. Give M2 its own role scoped to the `StreamArn` output and its DynamoDB resources. M2 consumes the existing [vehicle record contract](record_schema.md) with the existing partition key rule.

## SAM deployment procedure

### Local build

Run from the repository root with Python 3.12 on `PATH`, SAM CLI installed, and the [local checks](../README.md#local-verification) passing. SAM builds to `.aws-sam/build/`. See the [runbook](runbook.md#configuration-and-review) for the console ZIP.

```powershell
sam build --template-file template.yaml --no-cached
python scripts/render_console_template.py template.console.json
cfn-lint --template template.yaml template.console.json
```

### Review and execution after approval

1. Obtain the confirmed, dedicated TheClouders account ID and approval for cloud discovery. In a reviewed change, replace `UNCONFIRMED` in `Parameters.TheCloudersAccountId.AllowedValues` with that single quoted account ID. Rebuild the artifacts. The guard compares the operator-supplied ID with the template and the STS result for the fixed profile and Region. It independently rejects the known ThinkAlpha account. The CloudFormation rule rejects the placeholder, and the template condition limits every resource and output to the pinned account, Sydney, and the exact collector stack name. Treat the account pin as fixed once the stack exists. CloudFormation can remove resources when their condition changes to false. [CloudFormation conditions](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/conditions-section-structure.html)
2. Confirm that the approved bootstrap resources exist, including the private, encrypted, tagged artifact bucket in Sydney and the scoped CloudFormation execution role. Confirm that the deployment session for `mbta-aws` has scoped deployer permissions. Provisioning any bootstrap resource or changing IAM requires explicit approval. Using separate bootstrap resources lets SAM package the collector without a shared SAM-managed bucket.
3. Have an authorized operator create the MBTA API key as a Standard SecureString at `/theclouders/mbta/api-key` in the same Sydney project. Enter the secret through the authenticated Parameter Store console. Keep the value out of command arguments, the template, and logs. Confirm only parameter metadata. The collector uses the default AWS-managed `aws/ssm` key.
4. Run the guard before scoped discovery. Check the exact stack name, both workload tags if it exists, and ownership of the artifact bucket and execution role. After approval for artifact upload and change-set creation, run the guard again immediately before SAM, with the schedule disabled. This writes to S3 and CloudFormation and can create a stack record in `REVIEW_IN_PROGRESS`. [SAM deploy reference](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/sam-cli-command-reference-sam-deploy.html)

```powershell
$MbtaAws = @('--profile', 'mbta-aws', '--region', 'ap-southeast-2')
$MbtaStack = 'theclouders-mbta-dev'
$MbtaAccount = '<verified TheClouders project account ID>'
$MbtaArtifacts = "theclouders-mbta-${MbtaAccount}-ap-southeast-2-artifacts"
$MbtaCloudFormationRole = "arn:aws:iam::${MbtaAccount}:role/theclouders/mbta/theclouders-mbta-dev-cfn-role"

function Confirm-TheCloudersAccount {
    python scripts/verify_deployment_account.py --expected-account $MbtaAccount --check-build
    if ($LASTEXITCODE -ne 0) { throw 'TheClouders account verification failed.' }
}

& {
    Confirm-TheCloudersAccount
    aws cloudformation describe-stacks --stack-name $MbtaStack @MbtaAws
}

# Run separately after reviewing ownership and obtaining change-set approval.
& {
    Confirm-TheCloudersAccount
    sam deploy --template-file .aws-sam/build/template.yaml @MbtaAws `
      --stack-name $MbtaStack --s3-bucket $MbtaArtifacts --s3-prefix mbta/collector/dev `
      --role-arn $MbtaCloudFormationRole --capabilities CAPABILITY_NAMED_IAM `
      --tags Project=TheClouders Workload=MBTA `
      --parameter-overrides "TheCloudersAccountId=$MbtaAccount" ScheduleState=DISABLED `
      --no-execute-changeset
}
```

5. Set `$MbtaChangeSet` to the returned change-set ARN. Confirm the role in the SAM command, and review the change set's stack name, resource changes and replacements, tags, and `ScheduleState`. Execute the exact reviewed ARN after explicit approval.

```powershell
& {
    Confirm-TheCloudersAccount
    aws cloudformation describe-change-set --change-set-name $MbtaChangeSet --stack-name $MbtaStack @MbtaAws
}

# Run separately after explicit execution approval.
& {
    Confirm-TheCloudersAccount
    aws cloudformation execute-change-set --change-set-name $MbtaChangeSet --stack-name $MbtaStack @MbtaAws
    if ($LASTEXITCODE -ne 0) { throw 'Change-set execution failed.' }
    # For first deployment. Use stack-update-complete for an update.
    aws cloudformation wait stack-create-complete --stack-name $MbtaStack @MbtaAws
    if ($LASTEXITCODE -ne 0) { throw 'Stack completion could not be verified.' }
    aws cloudformation describe-stacks --stack-name $MbtaStack --query 'Stacks[0].{Role:RoleARN,Outputs:Outputs}' @MbtaAws
}
```

6. Give M2 the returned `StreamArn`. Allow S3 versioning to propagate, then separately obtain approval for one manual Lambda invocation. Confirm the raw archive, collector completion log, and M2 processing before requesting approval for a change set that sets `ScheduleState=ENABLED`. The [collector runbook](runbook.md) covers failures and replay.

## Sydney cost estimate

About **US$14.17 per 30-day month** at public Sydney list rates checked on 29 November 2026, before credits, allowances, taxes, and variable KMS API charges. The model assumes one shard, one poll per minute, one 50 KiB page and 30 vehicle records per poll, records within one 25 KB PUT unit, two seconds at 256 MiB per invocation, and 5 KiB of logs per poll. These are planning assumptions. Replace them with measured counts after the authorized smoke test.

| M1 service | Monthly calculation | USD |
| --- | --- | ---: |
| Kinesis shard | 720 hours × $0.0184 | 13.25 |
| Kinesis writes | 1.296 million PUT units × $0.0195 per million | 0.03 |
| S3 raw archive | 43,200 PUTs × $0.0055 per 1,000 and roughly 4.12 GiB at steady state × $0.025 per GiB-month | 0.34 |
| Lambda | 21,600 GB-s × $0.0000166667 and 43,200 × $0.20 per million requests | 0.37 |
| CloudWatch Logs | About 0.206 GiB ingested at $0.67 per GiB and seven days of storage at $0.033 per GiB-month | 0.14 |
| EventBridge Scheduler | 43,200 invocations × $1.20 per million at list rate | 0.05 |
| Standard Parameter Store | One Standard parameter with standard throughput | 0.00 |

The individual rows are rounded. A launched shard alone costs **US$13.25 per 30 days** with the schedule disabled. S3 steady-state storage includes up to roughly 60 days of bytes under the versioned lifecycle. A bootstrap artifact bucket holding 0.1 GiB with ten monthly PUTs adds under US$0.01. AWS-managed keys have no monthly key fee. Add US$0.03 per 10,000 billable symmetric KMS requests, including eligible Kinesis and Parameter Store activity. Retries, replay, extra pages, optional monitoring, and transfers can add charges. Scheduler's published allowance covers 14 million invocations per month when available. [Sydney Kinesis prices](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonKinesis/current/ap-southeast-2/index.json) · [S3](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonS3/current/ap-southeast-2/index.json) · [Lambda](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AWSLambda/current/ap-southeast-2/index.json) · [CloudWatch](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonCloudWatch/current/ap-southeast-2/index.json) · [EventBridge](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AWSEvents/current/ap-southeast-2/index.json) · [Scheduler allowance](https://aws.amazon.com/eventbridge/pricing/) · [KMS](https://aws.amazon.com/kms/pricing/) · [Parameter Store](https://aws.amazon.com/systems-manager/pricing/)

M2 runs in a separate stack. As a write-only sizing example, two one-unit Sydney DynamoDB Standard on-demand writes per record add about **US$1.84 per month** under the same volume. Estimate M2 compute, reads, storage, and any enhanced fan-out after its settings are known. [Sydney DynamoDB prices](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonDynamoDB/current/ap-southeast-2/index.json)
