# Nothing here needs changing for a normal run: `terraform apply` is enough.

variable "region" {
  type        = string
  default     = "us-east-1"
  description = "AWS Academy Learner Lab only allows us-east-1 and us-west-2."

  validation {
    condition     = contains(["us-east-1", "us-west-2"], var.region)
    error_message = "Learner Lab accounts can only use us-east-1 or us-west-2."
  }
}

variable "profile" {
  type        = string
  default     = "auto"
  description = "Workload shape: steady, mid or volatile. auto = the central store assigns one so the design stays balanced."

  validation {
    condition     = contains(["auto", "steady", "mid", "volatile"], var.profile)
    error_message = "profile must be auto, steady, mid or volatile."
  }
}

variable "seed" {
  type        = number
  default     = -1
  description = "Random seed for the workload. -1 = assigned automatically."
}

variable "total_sim_days" {
  type        = number
  default     = 14
  description = "Simulated days to play: 7 observed + 7 to forecast. One simulated hour is played per open-lab minute."
}

variable "base_requests_per_sim_hour" {
  type        = number
  default     = 600
  description = "Average requests per simulated hour before the profile shapes it."
}

variable "load_scale" {
  type        = number
  default     = 1
  description = "Multiplier on all traffic. Raise it for larger bills; keep an eye on the lab budget."
}

variable "max_requests_per_tick" {
  type        = number
  default     = 3600
  description = "Hard cap per simulated hour. Guards against a runaway bill."
}

variable "receipt_fraction" {
  type        = number
  default     = 0.2
  description = "Share of requests that also store a small receipt object in S3."
}

variable "lambda_memory_mb" {
  type        = number
  default     = 512
  description = "Memory of the application function."
}

variable "api_throttle_rps" {
  type        = number
  default     = 100
  description = "API Gateway steady request limit. A second cost guardrail."
}

variable "api_throttle_burst" {
  type        = number
  default     = 200
  description = "API Gateway burst request limit."
}

variable "name_prefix" {
  type        = string
  default     = "finops-lab"
  description = "Prefix for every resource name."
}

variable "ingest_url" {
  type        = string
  default     = ""
  description = "Central collection endpoint. Filled in by ingest.auto.tfvars. Empty = data stays in this account."
}

variable "ingest_key" {
  type        = string
  default     = ""
  sensitive   = true
  description = "Shared upload key for the central endpoint. Filled in by ingest.auto.tfvars."
}

variable "ec2_instance_type" {
  type        = string
  default     = "t3.micro"
  description = "Instance type of the VM (it also runs the load driver). Only types with a recorded list price are allowed."

  validation {
    condition     = contains(["t3.nano", "t3.micro", "t3.small"], var.ec2_instance_type)
    error_message = "ec2_instance_type must be t3.nano, t3.micro or t3.small (the types that have a list price in the pricing folder)."
  }
}

variable "ec2_volume_gb" {
  type        = number
  default     = 8
  description = "Size of the VM's root disk in GiB (gp3)."
}

variable "use_lab_role" {
  type        = bool
  default     = true
  description = "true (default): Learner Lab mode, every function and the VM use the lab's ready-made LabRole and LabInstanceProfile. false: personal-account mode, the stack creates its own small IAM roles (needs a normal AWS account that allows iam:CreateRole). Use scripts/deploy.sh --personal rather than setting this by hand."
}

variable "vm_instance_profile" {
  type        = string
  default     = "LabInstanceProfile"
  description = "Learner Lab mode only: the lab's ready-made instance profile. It lets the VM read and write the stack's tables without any keys. Leave as is. Ignored when use_lab_role is false."
}

variable "locust_version" {
  type        = string
  default     = "2.43.3"
  description = "Version of the Locust load-testing package the VM installs."
}

variable "tick_seconds" {
  type        = number
  default     = 60
  description = "Real seconds per simulated hour. 60 means one open-lab minute plays one simulated hour. Change only for quick tests."
}

variable "workload" {
  type        = string
  default     = "ecommerce"
  description = "Which application the stack runs: ecommerce (the shop) or encyclopedia (database-heavy reading site)."
  validation {
    condition     = contains(["ecommerce", "encyclopedia"], var.workload)
    error_message = "workload must be ecommerce or encyclopedia."
  }
}

variable "article_count" {
  type        = number
  default     = 2000
  description = "Encyclopedia only: how many articles are written into the database at deploy time."
}

variable "article_kb" {
  type        = number
  default     = 12
  description = "Encyclopedia only: size of one article in KB (it decides how many database units a page costs)."
}

variable "ce_interval_hours" {
  type        = number
  default     = 6
  description = "How often the collector asks Cost Explorer for the real bill, in hours. Each ask costs about one cent."
}

variable "ce_followup_days" {
  type        = number
  default     = 3
  description = "How many days after the run the collector keeps asking Cost Explorer (late charges appear with a delay)."
}
