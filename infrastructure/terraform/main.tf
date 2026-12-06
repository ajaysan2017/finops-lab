data "aws_caller_identity" "me" {}

locals {
  prefix         = var.name_prefix
  account_id     = data.aws_caller_identity.me.account_id
  module_version = "0.4.1"
  total_ticks    = var.total_sim_days * 24

  # Learner Lab blocks iam:CreateRole, so every function reuses the pre-made LabRole.
  # The ARN is built from the account id, so no IAM read permission is needed.
  # (Personal-account mode creates its own roles instead: see iam.tf.)
  lab_role_arn = "arn:aws:iam::${local.account_id}:role/LabRole"

  fn_api = "${local.prefix}-api"
  fn_gen = "${local.prefix}-generator"
  fn_col = "${local.prefix}-collector"

  bucket_name = "${local.prefix}-data-${local.account_id}"

  ec2_id = aws_instance.vm.id

  encyclopedia = var.workload == "encyclopedia"
  categories   = 20
}

# ---------------------------------------------------------------- data stores

# The workload table: only the application touches it, so its metered usage is clean.
resource "aws_dynamodb_table" "orders" {
  name         = "${local.prefix}-orders"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"

  attribute {
    name = "pk"
    type = "S"
  }
}

# The control table: run config, simulated-clock progress, tick log, upload cursors.
# Kept separate so bookkeeping never pollutes the workload's usage.
resource "aws_dynamodb_table" "state" {
  name         = "${local.prefix}-state"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"

  attribute {
    name = "pk"
    type = "S"
  }
}

# The S3 component: some requests also store a small receipt object here.
# The bucket is created by a small function (see the invocation below) instead of the aws_s3_bucket
# resource: some lab accounts explicitly deny a setting that resource always reads after creating a bucket.

# ------------------------------------------------------------------- the VM
# One small virtual machine. It is the stack's fixed-capacity resource (the thing a keep/kill decision is
# about) and it also runs the load driver: Locust shoppers that follow a real traffic curve. It needs no key
# pair and no open ports (nobody logs in). The Learner Lab stops it when a session ends; the conductor
# function starts it again at the next lab start, and the driver carries on from the last recorded hour.
# It uses the lab's ready-made instance profile (or, in personal-account mode, a small role of its own,
# see iam.tf), so it needs no keys.

data "aws_ami" "al2023" {
  most_recent = true
  owners      = ["amazon"]

  filter {
    name   = "name"
    values = ["al2023-ami-2023.*-x86_64"]
  }

  filter {
    name   = "architecture"
    values = ["x86_64"]
  }

  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }
}

resource "aws_instance" "vm" {
  # The code the VM downloads at boot is the zip of the api function; the tables and the API address
  # go into its settings, so all of them must exist first.
  depends_on = [
    aws_lambda_function.api, aws_dynamodb_table.state, aws_apigatewayv2_stage.default,
    aws_lambda_invocation.seed, # encyclopedia only: the articles must be in the database before the run starts
    aws_iam_role_policy.vm, aws_iam_role_policy_attachment.vm_ssm, # personal mode only (empty in the lab)
  ]

  ami                         = data.aws_ami.al2023.id
  instance_type               = var.ec2_instance_type
  iam_instance_profile        = local.vm_profile
  associate_public_ip_address = true # outbound only: the default security group allows nothing in
  monitoring                  = false

  # "standard" credits: if the driver ever needs more CPU than the baseline the VM slows down
  # instead of billing surplus credits that the cost model would not see.
  credit_specification {
    cpu_credits = "standard"
  }

  metadata_options {
    http_tokens = "required"
  }

  root_block_device {
    volume_size           = var.ec2_volume_gb
    volume_type           = "gp3"
    delete_on_termination = true
  }

  user_data = templatefile("${path.module}/vm_bootstrap.sh.tftpl", {
    region         = var.region
    function_name  = local.fn_api
    state_table    = aws_dynamodb_table.state.name
    api_base       = aws_apigatewayv2_api.http.api_endpoint
    base_requests  = var.base_requests_per_sim_hour
    load_scale     = var.load_scale
    max_per_tick   = var.max_requests_per_tick
    receipt_frac   = var.receipt_fraction
    tick_seconds   = var.tick_seconds
    locust_version = var.locust_version
    workload       = var.workload
    article_count  = var.article_count
    article_kb     = var.article_kb
  })

  tags = {
    Name    = "${local.prefix}-vm"
    Project = "finops-lab-experiment"
  }

  lifecycle {
    # A newer Amazon Linux image must not replace the instance in the middle of a run.
    ignore_changes = [ami]
  }
}

# ------------------------------------------------------------------ functions

data "archive_file" "lambda" {
  type        = "zip"
  source_dir  = "${path.module}/../lambda"
  output_path = "${path.module}/lambda.zip"
  excludes    = ["__pycache__", "tests"]
}

resource "aws_lambda_function" "bucket_mgr" {
  # Personal mode: the function's permissions must exist before it runs, and (on destroy) outlive it,
  # because the destroy-time call empties the bucket.
  depends_on = [aws_iam_role_policy.fn, terraform_data.iam_settle]

  function_name    = "${local.prefix}-bucket-manager"
  role             = local.fn_role_arn
  runtime          = "python3.12"
  architectures    = ["x86_64"]
  handler          = "bucket_mgr.handler"
  filename         = data.archive_file.lambda.output_path
  source_code_hash = data.archive_file.lambda.output_base64sha256
  memory_size      = 256
  timeout          = 300 # emptying a bucket at destroy time can take a while
}

# CRUD scope: runs once on `terraform apply` (creates the bucket) and once on `terraform destroy`
# (empties and removes it), so cleaning up works exactly like a normal resource.
resource "aws_lambda_invocation" "bucket" {
  function_name   = aws_lambda_function.bucket_mgr.function_name
  lifecycle_scope = "CRUD"

  input = jsonencode({
    bucket = local.bucket_name
    region = var.region
  })
}

# Encyclopedia only: fills the database with its articles (once, at deploy). Writing happens before the run's
# configuration is created, so these writes never fall inside the run's CloudWatch window.
resource "aws_lambda_function" "seeder" {
  count      = local.encyclopedia ? 1 : 0
  depends_on = [aws_iam_role_policy.fn, terraform_data.iam_settle]

  function_name    = "${local.prefix}-seeder"
  role             = local.fn_role_arn
  runtime          = "python3.12"
  architectures    = ["x86_64"]
  handler          = "seed.handler"
  filename         = data.archive_file.lambda.output_path
  source_code_hash = data.archive_file.lambda.output_base64sha256
  memory_size      = 512
  timeout          = 300
}

resource "aws_lambda_invocation" "seed" {
  count         = local.encyclopedia ? 1 : 0
  function_name = aws_lambda_function.seeder[0].function_name

  input = jsonencode({
    table      = aws_dynamodb_table.orders.name
    count      = var.article_count
    kb         = var.article_kb
    categories = local.categories
  })
}

resource "aws_lambda_function" "api" {
  depends_on = [aws_lambda_invocation.bucket, aws_lambda_invocation.seed]

  function_name    = local.fn_api
  role             = local.fn_role_arn
  runtime          = "python3.12"
  architectures    = ["x86_64"]
  handler          = "app.handler"
  filename         = data.archive_file.lambda.output_path
  source_code_hash = data.archive_file.lambda.output_base64sha256
  memory_size      = var.lambda_memory_mb
  timeout          = 10

  environment {
    variables = {
      TABLE         = aws_dynamodb_table.orders.name
      BUCKET        = local.bucket_name
      RECEIPT_BYTES = "2048"
      WORKLOAD      = var.workload
      ARTICLE_COUNT = tostring(var.article_count)
      ARTICLE_KB    = tostring(var.article_kb)
      CATEGORIES    = tostring(local.categories)
    }
  }
}

# The conductor: creates the run configuration, starts the VM when the lab has stopped it and stops it
# when the run is finished. The traffic itself is played by the load driver on the VM.
resource "aws_lambda_function" "generator" {
  depends_on = [aws_lambda_invocation.bucket, aws_lambda_invocation.seed]

  function_name    = local.fn_gen
  role             = local.fn_role_arn
  runtime          = "python3.12"
  architectures    = ["x86_64"]
  handler          = "gen.handler"
  filename         = data.archive_file.lambda.output_path
  source_code_hash = data.archive_file.lambda.output_base64sha256
  memory_size      = 256
  timeout          = 60

  environment {
    variables = {
      STATE_TABLE     = aws_dynamodb_table.state.name
      PROFILE         = var.profile
      SEED            = tostring(var.seed)
      TOTAL_TICKS     = tostring(local.total_ticks)
      INGEST_URL      = var.ingest_url
      INGEST_KEY      = var.ingest_key
      MODULE_VERSION  = local.module_version
      EC2_INSTANCE_ID = local.ec2_id
      ENVIRONMENT     = var.use_lab_role ? "learner_lab" : "personal_account"
      WORKLOAD        = var.workload
    }
  }
}

resource "aws_lambda_function" "collector" {
  depends_on = [aws_lambda_invocation.bucket]

  function_name    = local.fn_col
  role             = local.fn_role_arn
  runtime          = "python3.12"
  architectures    = ["x86_64"]
  handler          = "collect.handler"
  filename         = data.archive_file.lambda.output_path
  source_code_hash = data.archive_file.lambda.output_base64sha256
  memory_size      = 256
  timeout          = 120

  environment {
    variables = {
      STATE_TABLE      = aws_dynamodb_table.state.name
      ORDERS_TABLE     = aws_dynamodb_table.orders.name
      BUCKET           = local.bucket_name
      API_ID           = aws_apigatewayv2_api.http.id
      FN_API           = local.fn_api
      FN_GEN           = local.fn_gen
      FN_COL           = local.fn_col
      INGEST_URL       = var.ingest_url
      INGEST_KEY       = var.ingest_key
      MODULE_VERSION   = local.module_version
      LAMBDA_MEMORY_MB = tostring(var.lambda_memory_mb)
      LAMBDA_RUNTIME   = "python3.12"
      LAMBDA_ARCH      = "x86_64"
      API_THROTTLE_RPS = tostring(var.api_throttle_rps)
      BASE_REQUESTS    = tostring(var.base_requests_per_sim_hour)
      LOAD_SCALE       = tostring(var.load_scale)
      RECEIPT_FRACTION = tostring(var.receipt_fraction)
      EC2_INSTANCE_ID  = local.ec2_id
      EC2_TYPE         = var.ec2_instance_type
      EC2_VOLUME_GB    = tostring(var.ec2_volume_gb)
      CE_INTERVAL_S    = tostring(var.ce_interval_hours * 3600)
      CE_FOLLOWUP_DAYS = tostring(var.ce_followup_days)
    }
  }
}

# ------------------------------------------------------------------ front door

resource "aws_apigatewayv2_api" "http" {
  name          = "${local.prefix}-http"
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_integration" "lambda" {
  api_id                 = aws_apigatewayv2_api.http.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.api.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "any" {
  api_id    = aws_apigatewayv2_api.http.id
  route_key = "$default"
  target    = "integrations/${aws_apigatewayv2_integration.lambda.id}"
}

resource "aws_apigatewayv2_stage" "default" {
  api_id      = aws_apigatewayv2_api.http.id
  name        = "$default"
  auto_deploy = true

  # Guardrail: a runaway generator cannot burn the lab budget.
  default_route_settings {
    throttling_rate_limit  = var.api_throttle_rps
    throttling_burst_limit = var.api_throttle_burst
  }
}

resource "aws_lambda_permission" "apigw" {
  statement_id  = "AllowHttpApiInvoke"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.api.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.http.execution_arn}/*/*"
}

# ------------------------------------------------------------------ schedules
# These fire all the time. While the lab is closed the functions cannot run and
# the invocations fail harmlessly; when the lab opens, work resumes by itself.

resource "aws_cloudwatch_event_rule" "tick" {
  name                = "${local.prefix}-tick"
  schedule_expression = "rate(1 minute)"
}

resource "aws_cloudwatch_event_target" "tick" {
  rule = aws_cloudwatch_event_rule.tick.name
  arn  = aws_lambda_function.generator.arn
}

resource "aws_lambda_permission" "tick" {
  statement_id  = "AllowEventBridgeTick"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.generator.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.tick.arn
}

resource "aws_cloudwatch_event_rule" "collect" {
  name                = "${local.prefix}-collect"
  schedule_expression = "rate(10 minutes)"
}

resource "aws_cloudwatch_event_target" "collect" {
  rule = aws_cloudwatch_event_rule.collect.name
  arn  = aws_lambda_function.collector.arn
}

resource "aws_lambda_permission" "collect" {
  statement_id  = "AllowEventBridgeCollect"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.collector.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.collect.arn
}
