output "api_url" {
  value = aws_apigatewayv2_api.http.api_endpoint
}

output "state_table" {
  value = aws_dynamodb_table.state.name
}

output "data_bucket" {
  value = local.bucket_name
}

output "vm_instance_id" {
  value       = local.ec2_id
  description = "The VM that also runs the load driver. Console log: aws ec2 get-console-output --instance-id <id> --latest --output text"
}

output "next_step" {
  value = var.use_lab_role ? "Leave the lab open. Check progress any time with: ../scripts/status.sh" : "Nothing else to do. Check progress any time with: ../scripts/status.sh"
}
