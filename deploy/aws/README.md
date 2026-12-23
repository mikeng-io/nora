# Nora's files on AWS

For whoever runs Nora on a machine in AWS and wants her files in a bucket of their own account.
A small [CDK](https://docs.aws.amazon.com/cdk/v2/guide/home.html) app, `app.py`, writes one
CloudFormation template that asks for nothing. Its stack makes:

- **a private S3 bucket**, set up as [Files in Amazon S3](../../docs/operations/configuration.md#files-in-amazon-s3)
  asks, which also explains why. AWS chooses its name.
- **two sets of rights** (IAM policies) on that bucket: one for Nora, which reads, writes and
  deletes, and one for her public door, which reads and writes but deletes nothing. It makes no
  role: attach them to the ones your machine has.

## What it costs

Nothing is charged for the stack, the policies or an empty bucket. Files cost what
[S3 charges](https://aws.amazon.com/s3/pricing/), about $0.025 a month for each GB in Singapore, so
10 GB is about $0.25 a month, and requests add cents.

## Deploy

Choose the Region your machine is in. You need [uv](https://docs.astral.sh/uv/) and Node.js 22 or
later. In this folder, write the template:

```bash
uv run python app.py
```

That needs no AWS account. Then deploy it in one of two ways:

- **In the browser.** In the CloudFormation console choose *Create stack*, upload
  `cdk.out/Nora.template.json`, name the stack `Nora` and allow it to create IAM resources.
- **From the command line,** signed in to AWS: `npx aws-cdk@2 deploy`. It shows the rights and asks
  first. `cdk bootstrap` is not needed.

The stack's outputs say what is left to do:

1. Attach `WritePolicy` to the role Nora runs as, and `DoorPolicy` to the public door's role if it
   has its own.
2. Put the four lines of `ConfigToml` into `config.toml`, in place of any `[media.rustfs]` table
   that is there. [The guide](../../docs/operations/configuration.md#files-in-amazon-s3) shows them,
   and says what else Nora needs to start with a bucket.

## Take it away

1. Put back the `[media.rustfs]` table you had in `config.toml`, or take it out if you had none, and
   restart Nora. She does not start without her bucket, and no longer reaches the files in it.
2. Detach the two policies from their roles.
3. Delete the stack, in the console or with `npx aws-cdk@2 destroy`.

**The bucket and Nora's files stay,** still closed to the public, and still cost what they did. To
delete them for good, empty and delete the bucket in the S3 console: its name starts with
`nora-files`. A stack made again makes a new, empty bucket.

## Check a change

```bash
uv run pytest
```

It writes the template and reads it, with no AWS account.
