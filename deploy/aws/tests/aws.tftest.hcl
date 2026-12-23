# Everything is planned with a made-up AWS, so these need no account and reach none.
mock_provider "aws" {
  override_during = plan

  mock_resource "aws_s3_bucket" {
    defaults = { arn = "arn:aws:s3:::test-nora-files" }
  }
  mock_data "aws_caller_identity" {
    defaults = { account_id = "123456789012" }
  }
}

variables {
  region = "ap-southeast-1"
  name   = "test-nora"
}

run "public_access_is_blocked" {
  command = plan

  assert {
    condition     = aws_s3_bucket_public_access_block.files.bucket == "test-nora-files"
    error_message = "The block is on another bucket."
  }
  assert {
    condition     = aws_s3_bucket_public_access_block.files.block_public_acls == true
    error_message = "Public ACLs can be set."
  }
  assert {
    condition     = aws_s3_bucket_public_access_block.files.block_public_policy == true
    error_message = "A public bucket policy can be set."
  }
  assert {
    condition     = aws_s3_bucket_public_access_block.files.ignore_public_acls == true
    error_message = "Public ACLs are obeyed."
  }
  assert {
    condition     = aws_s3_bucket_public_access_block.files.restrict_public_buckets == true
    error_message = "A public bucket policy is obeyed."
  }
}

run "requests_without_tls_are_denied" {
  command = plan

  assert {
    condition     = aws_s3_bucket_policy.files.bucket == "test-nora-files"
    error_message = "The policy is on another bucket."
  }
  assert {
    condition = jsondecode(aws_s3_bucket_policy.files.policy).Statement == [{
      Sid       = "OnlyTls"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = ["arn:aws:s3:::test-nora-files", "arn:aws:s3:::test-nora-files/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
    error_message = "The bucket and its files do not refuse everybody who comes without TLS."
  }
}

run "a_bucket_with_files_is_not_destroyed" {
  command = plan

  assert {
    condition     = aws_s3_bucket.files.force_destroy != true
    error_message = "A destroy would delete the files."
  }
}

run "the_writer_reads_writes_and_deletes_here_only" {
  command = plan

  assert {
    condition = jsondecode(aws_iam_policy.files["write"].policy).Statement == [
      {
        Effect    = "Allow"
        Action    = ["s3:ListBucket"]
        Resource  = "arn:aws:s3:::test-nora-files"
        Condition = { StringEquals = { "aws:ResourceAccount" = "123456789012" } }
      },
      {
        Effect    = "Allow"
        Action    = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
        Resource  = "arn:aws:s3:::test-nora-files/*"
        Condition = { StringEquals = { "aws:ResourceAccount" = "123456789012" } }
      },
    ]
    error_message = "The writer's rights are not the ones the guide names, on this bucket and account."
  }
}

run "the_reader_only_reads_here" {
  command = plan

  assert {
    condition = jsondecode(aws_iam_policy.files["read"].policy).Statement == [
      {
        Effect    = "Allow"
        Action    = ["s3:ListBucket"]
        Resource  = "arn:aws:s3:::test-nora-files"
        Condition = { StringEquals = { "aws:ResourceAccount" = "123456789012" } }
      },
      {
        Effect    = "Allow"
        Action    = ["s3:GetObject"]
        Resource  = "arn:aws:s3:::test-nora-files/*"
        Condition = { StringEquals = { "aws:ResourceAccount" = "123456789012" } }
      },
    ]
    error_message = "The reader's rights are not the ones the guide names, on this bucket and account."
  }
}
