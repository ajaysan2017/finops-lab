output "ingest_url" {
  value = aws_apigatewayv2_api.http.api_endpoint
}

output "ingest_key" {
  value     = random_password.ingest_key.result
  sensitive = true
}

output "bucket" {
  value = aws_s3_bucket.data.bucket
}

# Paste-ready content for ../terraform/ingest.auto.tfvars:
#   terraform output -raw student_tfvars > ../terraform/ingest.auto.tfvars
output "student_tfvars" {
  sensitive = true
  value     = "ingest_url = \"${aws_apigatewayv2_api.http.api_endpoint}\"\ningest_key = \"${random_password.ingest_key.result}\"\n"
}
