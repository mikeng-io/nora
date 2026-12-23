variable "region" {
  description = "The AWS Region that keeps the files, such as ap-southeast-1."
  type        = string
}

variable "name" {
  description = "What everything made here is called: my-nora makes the bucket my-nora-files. Small letters, digits and hyphens. No other AWS customer may have a bucket of that name."
  type        = string
}
