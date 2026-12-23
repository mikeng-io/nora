"""Nora's AWS deployment, written as one CloudFormation template that needs nothing beside it."""

from aws_cdk import App, CfnOutput, LegacyStackSynthesizer, RemovalPolicy, Stack
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3 as s3

app = App(outdir="cdk.out", analytics_reporting=False)
# The other synthesizers name roles or a bucket that only a bootstrapped account has.
stack = Stack(app, "Nora", synthesizer=LegacyStackSynthesizer())

files = s3.Bucket(
    stack, "Files",
    block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
    enforce_ssl=True,
    removal_policy=RemovalPolicy.RETAIN,
)
files.policy.apply_removal_policy(RemovalPolicy.RETAIN)  # the rule that asks for TLS

# A bucket of the same name in somebody else's account is never used.
in_this_account = {"StringEquals": {"aws:ResourceAccount": stack.account}}


def rights(name: str, on_the_bucket: list[str], on_a_file: list[str]) -> iam.ManagedPolicy:
    """`on_the_bucket`, and `on_a_file` to what is in it. CDK's own grants give more."""
    return iam.ManagedPolicy(stack, name, statements=[
        iam.PolicyStatement(
            actions=on_the_bucket, resources=[files.bucket_arn], conditions=in_this_account),
        iam.PolicyStatement(
            actions=on_a_file, resources=[files.arn_for_objects("*")],
            conditions=in_this_account),
    ])


write = rights(
    "FilesWrite", ["s3:ListBucket", "s3:ListBucketMultipartUploads"],
    ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload"])
door = rights(
    "FilesDoor", ["s3:ListBucket"],
    ["s3:GetObject", "s3:PutObject", "s3:AbortMultipartUpload"])

CfnOutput(stack, "ConfigToml", value=f"""\
[media.rustfs]
enabled = true
region = "{stack.region}"
bucket = "{files.bucket_name}"
""", description="What goes into config.toml, in place of any [media.rustfs] already there.")
CfnOutput(stack, "WritePolicy", value=write.managed_policy_arn,
          description="Attach it to the role Nora runs as.")
CfnOutput(stack, "DoorPolicy", value=door.managed_policy_arn,
          description="Attach it to the role of the public door, if it has its own.")

app.synth()
