# Nora on AWS

For whoever runs Nora in AWS. A small
[CDK](https://docs.aws.amazon.com/cdk/v2/guide/home.html) app, `app.py`, writes one CloudFormation
template. It asks for the address of a PostgreSQL, of Nora's image and of her four files. Its stack
makes:

- **a private S3 bucket**, set up as [Files in Amazon S3](../../docs/operations/configuration.md#files-in-amazon-s3)
  asks, which also explains why. AWS chooses its name.
- **two sets of rights** (IAM policies) on that bucket: one for Nora, which reads, writes and
  deletes, and one for her public door, which reads and writes but deletes nothing.
- **the sign-in service**: Ory Kratos and Keto in one small Fargate task, at the versions and with
  the settings of [`deploy/ory/`](../ory/README.md). What Nora uses them for is in
  [Ory pinned surface](../../docs/operations/ory.md).
- **an address in front of it** (an API Gateway HTTP API) that lets only calls signed by the right
  AWS role through, and two sets of rights to call it.

- **Nora's web API** ([`nora public-door`](../../docs/operations/configuration.md#the-public-api-door))
  as a Lambda function with an address of its own, and a second function that brings her database's
  schema up to date before each new image is used.

The rest of Nora does not run here yet: no function answers a message or sends a sign-in code. For a
Nora on a machine of yours it makes no role: attach the rights to the one the machine has. She signs
her calls to the sign-in service as that role.

## What it costs

At list price, a month of 730 hours, with nobody signing in:

| | Singapore | N. Virginia |
|---|---:|---:|
| [Fargate](https://aws.amazon.com/fargate/pricing/), a quarter ARM CPU and 0.5 GB | $9.00 | $7.21 |
| [the task's public address](https://aws.amazon.com/vpc/pricing/) | $3.65 | $3.65 |
| [four secrets](https://aws.amazon.com/secrets-manager/pricing/) | $1.60 | $1.60 |
| [the private name the gateway finds it by](https://aws.amazon.com/route53/pricing/) | $0.50 | $0.50 |
| the secret with Nora's files | $0.40 | $0.40 |
| [her last two images](https://aws.amazon.com/ecr/pricing/), 0.4 GB each | $0.08 | $0.08 |
| **together** | **$15.23** | **$13.44** |

The [functions](https://aws.amazon.com/lambda/pricing/) cost nothing while nobody calls them. A thousand
calls cost less than $0.01. A start is paid as well: a thousand of them, at 9 seconds each, cost about
$0.21. On top come [calls](https://aws.amazon.com/api-gateway/pricing/), at about $1 a million, logs, which
are kept for 30 days, and the files, at about $0.025 a month for each GB
[in S3](https://aws.amazon.com/s3/pricing/). The database is paid where you have it.

## Deploy

You need a PostgreSQL that answers over TLS with a certificate from a public authority,
in or near the Region your machine is in, and its address with a role that may make roles and
databases, and that owns the database in the address. On
[Neon](https://neon.com/docs/connect/connect-from-any-app) that is the project's own role and
database, not the one named `postgres`; copy the address with *Connection pooling* off:

```
postgresql://ROLE:PASSWORD@HOST/DATABASE
```

One PostgreSQL server holds one installation: a second one would take over the sign-in databases of
the first.

You also need Docker, [uv](https://docs.astral.sh/uv/), Node.js 22 or later, which writing the
template uses, and the [AWS command line](https://docs.aws.amazon.com/cli/), signed in.

**1. Nora's image.** A function takes its image only from your own account's registry, in the
stack's Region, and only for one kind of processor, here ARM. In the root of this repository, with a
new `TAG` for each image:

```bash
REGISTRY=ACCOUNT.dkr.ecr.REGION.amazonaws.com
aws ecr create-repository --repository-name nora   # once, and the rule below too
aws ecr put-lifecycle-policy --repository-name nora --lifecycle-policy-text '{"rules": [
  {"rulePriority": 1, "action": {"type": "expire"}, "selection": {
    "tagStatus": "any", "countType": "imageCountMoreThan", "countNumber": 2}}]}'
aws ecr get-login-password | docker login --username AWS --password-stdin "$REGISTRY"
docker build --platform linux/arm64 --network=host -t nora .
docker build --platform linux/arm64 --provenance=false -t "$REGISTRY/nora:TAG" deploy/aws
docker push "$REGISTRY/nora:TAG"
```

The rule keeps the last two images and deletes older ones, so do not push a third while the stack
still uses the first.

**2. Nora's four files,** as [the guide](../../docs/operations/configuration.md) describes them, in
one secret. It holds at most 64 KB, so the command leaves out empty lines and comments. `config.toml` needs `portal_origin` in `[api.public]`, and `[media]`
its key in `secret.toml`. Leave out `endpoint` in `[media.rustfs]` and the two keys
`kratos_admin_key_env` and `keto_key_env`, and set `enabled = false` in `[obs.tracing]`. The
database, the bucket and the sign-in service are filled in for you. In the folder with the files:

```bash
python3 -c 'import json, sys; print(json.dumps({name: "".join(
  line for line in open(name) if line.strip()[:1] not in ("", "#")) for name in sys.argv[1:]}))' \
  config.toml identity.toml policy.toml secret.toml |
  aws secretsmanager create-secret --name nora-files --secret-string file:///dev/stdin
```

It prints the secret's `ARN`. To change the files later, end the command with
`aws secretsmanager put-secret-value --secret-id nora-files --secret-string file:///dev/stdin`.

**3. The stack.** In this folder, `uv run python app.py` writes the template, with no AWS account.
Then deploy it in one of two ways:

- **In the browser.** In the CloudFormation console choose *Create stack*, upload
  `cdk.out/Nora.template.json`, name the stack `Nora`, paste the database's address, the image's
  (`ImageUri`) and the secret's ARN (`NoraFiles`), and allow it to create IAM resources.
- **From the command line.** The address is not kept in your shell's history this way:

  ```bash
  read -rs ADDRESS && aws cloudformation deploy --stack-name Nora --capabilities CAPABILITY_IAM \
    --template-file cdk.out/Nora.template.json --parameter-overrides DatabaseAddress="$ADDRESS" \
    ImageUri="$REGISTRY/nora:TAG" NoraFiles=ARN
  ```

  A later one keeps every value you leave out.

A new AWS account may run only 10 functions at once, which also protects the database. An older one
may run 1,000, and Neon's smallest database takes about 105 connections. On such an account, keep
the web API to 5 at once; the stack leaves this as you set it:

```bash
aws lambda put-function-concurrency --reserved-concurrent-executions 5 --function-name "$(
  aws cloudformation describe-stack-resource --stack-name Nora --logical-resource-id PublicDoor \
    --query StackResourceDetail.PhysicalResourceId --output text)"
```

The task makes a database and a role for each service, fills them, and starts. If it cannot, it
stops, and after a few tries the stack fails and is undone; the reason stays in the CloudWatch log
group whose name starts with `Nora-SignInLog`. The usual one is a wrong address. Delete a stack
whose first try failed before you make it again: CloudFormation cannot update it.

When the database's schema cannot be brought up to date, the stack fails at `Schema` and shows why.
What keeps the web API from starting is in the log group whose name starts with `Nora-FunctionLog`.
`PublicDoorAddress` is where it answers: `/live`, and `/ready` once the database and the sign-in
service answer too.

For a Nora on a machine of yours, the stack's other outputs say what is left to do:

1. Attach `WritePolicy` to the role Nora runs as, and `DoorPolicy` to the public door's role if it
   has its own.
2. Put the four lines of `ConfigToml` into `config.toml`, in place of any `[media.rustfs]` table
   that is there. [The guide](../../docs/operations/configuration.md#files-in-amazon-s3) shows them,
   and says what else Nora needs to start with a bucket.
3. Attach `SignInAdminPolicy` to the role Nora runs as. Whoever has the policy can sign in as
   anybody, make people and change what they may do.
   `SignInPolicy` opens `/kratos-public/` and `/keto-read/` alone, which is not enough for her.
4. Put the lines of `SignInToml` into `config.toml`, in the table `[identity.managed]`, in place of
   the same keys there, and take out `kratos_admin_key_env` and `keto_key_env`.
   [On AWS](../../docs/operations/ory.md#on-aws) says what they do, and how and from where a new
   installation gets its first admin.

When the database's address or its password changes, update the stack with the new address, and then
choose *Force new deployment* on its service in the ECS console: a running task does not read it
again. A function that is running does not either, nor a change to Nora's files; any change to its
configuration, such as its description, starts it anew.

## How it is kept closed

- The pasted address goes into AWS Secrets Manager, and only the task's first step reads it. AWS
  makes every other credential, and each service gets its own alone.
- Every connection to the database checks its certificate.
- Kratos and Keto cannot open the database in the address, where Nora keeps her own data. Every
  other role that could log in still can; one you make later needs `GRANT CONNECT` on it.
- The task has a public address to reach the database and its images, because a NAT gateway costs
  more than all of this. Nothing on the internet can open a connection to it: only the gateway can.
- The four doors of Kratos and Keto listen inside the task only. A small nginx passes each call to
  the one door the gateway names in a header, which a caller cannot set. Keto also opens two ports
  of its own, 4468 and 4469, on every address of the task; the task's security group closes them.

- The web API's address is open to the internet, and Nora's door decides who gets in, as at home. Its
  function reads the files, the address of the database and the bucket, and may call every door of the
  sign-in service, because it opens people's sessions there.
- Each run of it answers one call at a time, and one is cut off after a minute. When the account
  has no run left, a call is refused.

## Take it away

1. Put back what you had in `config.toml` for `[media.rustfs]` and `[identity.managed]`, or take it
   out if you had nothing there, and restart Nora. She does not start without her bucket, and no longer reaches the files in it.
2. Detach the policies from their roles.
3. Delete the stack, in the console or with `aws cloudformation delete-stack --stack-name Nora`,
   and then the secret `nora-files` and the registry `nora`, which it did not make.

**The bucket and Nora's files stay,** still closed to the public, and still cost what they did. To
delete them for good, empty and delete the bucket in the S3 console: its name starts with
`nora-files`. A stack made again makes a new, empty bucket.

**The people and their rights stay too,** in your PostgreSQL, and a stack made again with the same
address finds them. To delete them for good, run there `DROP DATABASE kratos; DROP DATABASE keto;`
and then `DROP ROLE kratos; DROP ROLE keto;`.

The two log groups stay as well, and empty themselves after 30 days.

## Check a change

```bash
uv run pytest               # writes the template and reads it, with no AWS account
uv run pytest test_run.py   # runs its task and functions in Docker, against a PostgreSQL with TLS
```

CI runs only the first.
