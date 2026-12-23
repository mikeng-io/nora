output "config_toml" {
  description = "What goes into config.toml."
  value       = <<-EOT
    [media.rustfs]
    enabled = true
    region = "${var.region}"
    bucket = "${aws_s3_bucket.files.bucket}"
  EOT
}

output "write_policy_arn" {
  description = "Attach this to the role Nora runs as."
  value       = aws_iam_policy.files["write"].arn
}

output "read_policy_arn" {
  description = "Attach this to the role of the public door, if it has one of its own."
  value       = aws_iam_policy.files["read"].arn
}
