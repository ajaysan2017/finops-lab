variable "region" {
  type        = string
  default     = "eu-west-1"
  description = "Region of your always-on personal account."
}

variable "name_prefix" {
  type    = string
  default = "finops-central"
}

variable "api_throttle_rps" {
  type        = number
  default     = 10
  description = "Upload requests per second across all students (about 3 per student per hour is typical)."
}

variable "api_throttle_burst" {
  type    = number
  default = 20
}

variable "alert_email" {
  type        = string
  default     = ""
  description = "Optional. Gets an email when this account passes 80% of the monthly budget."
}

variable "monthly_budget_usd" {
  type    = number
  default = 10
}
