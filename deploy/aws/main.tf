terraform {
  required_version = ">= 1.14"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
  }
}

provider "aws" {
  region = var.region
}

data "aws_caller_identity" "current" {}

# As S3 makes it: encrypted, no old versions, and not deleted while it holds a file.
resource "aws_s3_bucket" "files" {
  bucket = "${var.name}-files"
}

resource "aws_s3_bucket_public_access_block" "files" {
  bucket                  = aws_s3_bucket.files.bucket
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_policy" "files" {
  bucket = aws_s3_bucket.files.bucket
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "OnlyTls"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [aws_s3_bucket.files.arn, "${aws_s3_bucket.files.arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
}

# What each role may do with a file. Both may also list the bucket.
locals {
  file_rights = {
    write = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    read  = ["s3:GetObject"]
  }
}

resource "aws_iam_policy" "files" {
  for_each = local.file_rights

  name = "${aws_s3_bucket.files.bucket}-${each.key}"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      for right in [
        { actions = ["s3:ListBucket"], on = aws_s3_bucket.files.arn },
        { actions = each.value, on = "${aws_s3_bucket.files.arn}/*" },
        ] : {
        Effect   = "Allow"
        Action   = right.actions
        Resource = right.on
        # The name can pass to another account once the bucket is deleted.
        Condition = { StringEquals = {
          "aws:ResourceAccount" = data.aws_caller_identity.current.account_id
        } }
      }
    ]
  })
}
