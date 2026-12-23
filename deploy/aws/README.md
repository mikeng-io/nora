# Nora on AWS

For whoever runs Nora on a machine in AWS. A small
[CDK](https://docs.aws.amazon.com/cdk/v2/guide/home.html) app, `app.py`, writes one CloudFormation
template that asks for one thing, the address of a PostgreSQL. Its stack makes:

- **a private S3 bucket**, set up as [Files in Amazon S3](../../docs/operations/configuration.md#files-in-amazon-s3)
  asks, which also explains why. AWS chooses its name.
- **two sets of rights** (IAM policies) on that bucket: one for Nora, which reads, writes and
  deletes, and one for her public door, which reads and writes but deletes nothing.
- **the sign-in service**: Ory Kratos and Keto in one small Fargate task, at the versions and with
  the settings of [`deploy/ory/`](../ory/README.md). What Nora uses them for is in
  [Ory pinned surface](../../docs/operations/ory.md).
- **an address in front of it** (an API Gateway HTTP API) that lets only calls signed by the right
  AWS role through, and two sets of rights to call it.

It makes no role for Nora: attach the rights to the ones your machine has. Nora signs her calls to
the sign-in service as that role.

## What it costs

At list price, a month of 730 hours, with nobody signing in:

| | Singapore | N. Virginia |
|---|---:|---:|
| [Fargate](https://aws.amazon.com/fargate/pricing/), a quarter ARM CPU and 0.5 GB | $9.00 | $7.21 |
| [the task's public address](https://aws.amazon.com/vpc/pricing/) | $3.65 | $3.65 |
| [four secrets](https://aws.amazon.com/secrets-manager/pricing/) | $1.60 | $1.60 |
| [the private name the gateway finds it by](https://aws.amazon.com/route53/pricing/) | $0.50 | $0.50 |
| **together** | **$14.75** | **$12.96** |

On top come [calls](https://aws.amazon.com/api-gateway/pricing/), at about $1 a million, logs, which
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

You also need [uv](https://docs.astral.sh/uv/) and Node.js 22 or later. In this folder, write the
template:

```bash
uv run python app.py
```

That needs no AWS account. Then deploy it in one of two ways:

- **In the browser.** In the CloudFormation console choose *Create stack*, upload
  `cdk.out/Nora.template.json`, name the stack `Nora`, paste the address and allow it to create IAM
  resources.
- **From the command line,** signed in to AWS. It shows the rights and asks first. `cdk bootstrap`
  is not needed. The address is not kept in your shell's history this way:

  ```bash
  read -rs ADDRESS && npx aws-cdk@2 deploy --parameters DatabaseAddress="$ADDRESS"
  ```

The task makes a database and a role for each service, fills them, and starts. If it cannot, it
stops, and after a few tries the stack fails and is undone; the reason stays in the CloudWatch log
group whose name starts with `Nora-SignInLog`. The usual one is a wrong address. Delete a stack
whose first try failed before you make it again: CloudFormation cannot update it.

The stack's outputs say what is left to do:

1. Attach `WritePolicy` to the role Nora runs as, and `DoorPolicy` to the public door's role if it
   has its own.
2. Put the four lines of `ConfigToml` into `config.toml`, in place of any `[media.rustfs]` table
   that is there. [The guide](../../docs/operations/configuration.md#files-in-amazon-s3) shows them,
   and says what else Nora needs to start with a bucket.
3. Attach `SignInAdminPolicy` to the role Nora runs as and to the public door's: both use
   `/kratos-admin/`, and the public door opens every session there. Whoever has the policy can sign
   in as anybody, make people and change what they may do.
   `SignInPolicy` opens `/kratos-public/` and `/keto-read/` alone, which is not enough for either.
4. Put the lines of `SignInToml` into `config.toml`, in the table `[identity.managed]`, in place of
   the same keys there, and take out `kratos_admin_key_env` and `keto_key_env`.
   [On AWS](../../docs/operations/ory.md#on-aws) says what they do, and what is still missing
   before a new installation can use them.

When the database's address or its password changes, update the stack with the new address, and then
choose *Force new deployment* on its service in the ECS console: a running task does not read it
again.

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

## Take it away

1. Put back what you had in `config.toml` for `[media.rustfs]` and `[identity.managed]`, or take it
   out if you had nothing there, and restart Nora. She does not start without her bucket, and no longer reaches the files in it.
2. Detach the policies from their roles.
3. Delete the stack, in the console or with `npx aws-cdk@2 destroy`.

**The bucket and Nora's files stay,** still closed to the public, and still cost what they did. To
delete them for good, empty and delete the bucket in the S3 console: its name starts with
`nora-files`. A stack made again makes a new, empty bucket.

**The people and their rights stay too,** in your PostgreSQL, and a stack made again with the same
address finds them. To delete them for good, run there `DROP DATABASE kratos; DROP DATABASE keto;`
and then `DROP ROLE kratos; DROP ROLE keto;`.

The service's log group stays as well, and empties itself after 30 days.

## Check a change

```bash
uv run pytest               # writes the template and reads it, with no AWS account
uv run pytest test_run.py   # runs its task in Docker, against a PostgreSQL with TLS
```

CI runs only the first.
