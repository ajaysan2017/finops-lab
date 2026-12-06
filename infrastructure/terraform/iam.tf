# Permissions.
#
# Learner Lab mode (use_lab_role = true, the default): nothing is created here. Every function runs as the
# lab's LabRole and the VM uses LabInstanceProfile, because the lab does not allow iam:CreateRole.
#
# Personal-account mode (use_lab_role = false): a normal AWS account does not have LabRole, so this file
# creates two small roles, one for the functions and one for the VM. Each only allows what the stack uses.
# Everything is named after name_prefix, so several stacks can live side by side in one account.

locals {
  fn_role_arn = var.use_lab_role ? local.lab_role_arn : one(aws_iam_role.fn[*].arn)
  vm_profile  = var.use_lab_role ? (var.vm_instance_profile != "" ? var.vm_instance_profile : null) : one(aws_iam_instance_profile.vm[*].name)
}

# ------------------------------------------------------------ the functions

resource "aws_iam_role" "fn" {
  count = var.use_lab_role ? 0 : 1

  name = "${local.prefix}-fn"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "fn" {
  count = var.use_lab_role ? 0 : 1

  name = "${local.prefix}-fn"
  role = aws_iam_role.fn[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "Logs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "*"
      },
      {
        Sid    = "Tables"
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem", "dynamodb:BatchGetItem", "dynamodb:PutItem", "dynamodb:UpdateItem",
          "dynamodb:DeleteItem", "dynamodb:BatchWriteItem", "dynamodb:Query", "dynamodb:Scan", "dynamodb:DescribeTable",
        ]
        Resource = [aws_dynamodb_table.orders.arn, aws_dynamodb_table.state.arn]
      },
      {
        Sid    = "Bucket"
        Effect = "Allow"
        Action = [
          "s3:CreateBucket", "s3:DeleteBucket", "s3:ListBucket", "s3:GetBucketLocation",
          "s3:PutObject", "s3:GetObject", "s3:DeleteObject",
        ]
        Resource = ["arn:aws:s3:::${local.bucket_name}", "arn:aws:s3:::${local.bucket_name}/*"]
      },
      {
        # The conductor starts the VM after a stop and stops it when the run is finished.
        # (Not tied to one instance id: the instance is created after this policy.)
        Sid      = "VmPower"
        Effect   = "Allow"
        Action   = ["ec2:StartInstances", "ec2:StopInstances"]
        Resource = "arn:aws:ec2:${var.region}:${local.account_id}:instance/*"
      },
      {
        # What the collector reads: the VM's details, the usage metrics and Cost Explorer.
        Sid    = "ReadOnlyMeters"
        Effect = "Allow"
        Action = [
          "ec2:DescribeInstances", "ec2:DescribeInstanceTypes", "ec2:DescribeVolumes", "ec2:DescribeImages",
          "cloudwatch:GetMetricData", "cloudwatch:GetMetricStatistics", "cloudwatch:ListMetrics",
          "ce:GetCostAndUsage",
        ]
        Resource = "*"
      },
    ]
  })
}

# A new policy takes a few seconds to take effect everywhere. The first function call (it creates the
# bucket) must not run before that, so personal mode waits a moment here.
resource "terraform_data" "iam_settle" {
  count      = var.use_lab_role ? 0 : 1
  depends_on = [aws_iam_role_policy.fn]

  provisioner "local-exec" {
    command = "sleep 25"
  }
}

# ---------------------------------------------------------------- the VM

resource "aws_iam_role" "vm" {
  count = var.use_lab_role ? 0 : 1

  name = "${local.prefix}-vm"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "ec2.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "vm" {
  count = var.use_lab_role ? 0 : 1

  name = "${local.prefix}-vm"
  role = aws_iam_role.vm[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        # The load driver reads the run settings and writes one row per simulated hour.
        Sid    = "ControlTable"
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem", "dynamodb:BatchGetItem", "dynamodb:PutItem", "dynamodb:UpdateItem",
          "dynamodb:Query", "dynamodb:DescribeTable",
        ]
        Resource = aws_dynamodb_table.state.arn
      },
      {
        # At every boot the VM downloads the stack's code through the api function.
        Sid      = "FetchCode"
        Effect   = "Allow"
        Action   = ["lambda:GetFunction"]
        Resource = "arn:aws:lambda:${var.region}:${local.account_id}:function:${local.fn_api}"
      },
    ]
  })
}

# Lets you open a shell on the VM from the AWS console (Session Manager) if you ever need to debug it.
# No port is opened and no key pair is used.
resource "aws_iam_role_policy_attachment" "vm_ssm" {
  count = var.use_lab_role ? 0 : 1

  role       = aws_iam_role.vm[0].name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_instance_profile" "vm" {
  count = var.use_lab_role ? 0 : 1

  name = "${local.prefix}-vm"
  role = aws_iam_role.vm[0].name
}
