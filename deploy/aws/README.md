# Nora's files on AWS, made by Terraform

For whoever runs Nora on a machine in AWS and wants her files in a bucket of their own account.
It makes:

- **a private S3 bucket**, set up as [Files in Amazon S3](../../docs/operations/configuration.md#files-in-amazon-s3)
  asks, which also explains why.
- **two sets of rights** (IAM policies) on that bucket: `write` for Nora, `read` for her public
  door. It makes no role: attach them to the ones your machine has.

## What it costs

Nothing is charged for the policies or an empty bucket. Files cost what
[S3 charges](https://aws.amazon.com/s3/pricing/), about $0.025 a month for each GB in Singapore, so
10 GB is about $0.25 a month, and requests add cents.

## Apply

You need Terraform 1.14 or later, and an AWS sign-in on your own machine that may make buckets and
IAM policies. Emptying the bucket later also takes the AWS command line. Write your values to `terraform.tfvars` in this folder:

```hcl
region = "ap-southeast-1"
name   = "my-nora"
```

```bash
terraform init
terraform apply
```

It shows what it will make and asks first. Then:

1. Attach the policy `write_policy_arn` names to the role Nora runs as, and the one `read_policy_arn`
   names to the public door's role if it has its own.
2. Put what `terraform output -raw config_toml` prints into `config.toml`, in place of the
   `[media.rustfs]` table that is there.
   [The guide](../../docs/operations/configuration.md#files-in-amazon-s3) says what else Nora needs to start with it.

**Keep the state.** Terraform remembers what it made in `terraform.tfstate`, in this folder. It holds
your account number, the identity you applied with, and no secret. To keep it elsewhere, add a `backend.tf` with a
[backend](https://developer.hashicorp.com/terraform/language/backend) of your choice before
`terraform init`. Git ignores the state, `backend.tf` and `terraform.tfvars`.

## Take it away

1. Take the `[media.rustfs]` lines out of `config.toml` and restart Nora. She does not start
   without her bucket.
2. Detach the two policies from their roles.
3. Empty the bucket. This deletes Nora's files for good:
   `aws s3 rm s3://my-nora-files --recursive`
4. `terraform destroy`

While the bucket holds files AWS refuses to delete it. Its rules are gone by then, and
`terraform apply` puts them back. Attach the two policies again then.
A new `name` or `region` means a new bucket, and Terraform tries to delete the old one in the same way.

## Check a change

These need no AWS account and call none:

```bash
terraform fmt -check -recursive
terraform init -backend=false
terraform validate
terraform test
```
