"""Static check, because `terraform validate` needs the provider registry.

Every var./local./resource/data reference in the .tf files must point at
something that is declared. This does NOT replace `terraform validate`.
"""
import glob
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def check(directory):
    text = ""
    for p in glob.glob(os.path.join(directory, "*.tf")):
        with open(p) as f:
            text += "\n" + f.read()
    no_comments = re.sub(r"(?m)^\s*#.*$", "", text)
    resources = set(re.findall(r'(?m)^resource\s+"(\w+)"\s+"(\w+)"', no_comments))
    datas = set(re.findall(r'(?m)^data\s+"(\w+)"\s+"(\w+)"', no_comments))
    variables = set(re.findall(r'(?m)^variable\s+"(\w+)"', no_comments))
    locals_ = set()
    for block in re.findall(r"(?ms)^locals\s*\{(.*?)^\}", no_comments):
        locals_ |= set(re.findall(r"(?m)^\s{2}(\w+)\s*=", block))
    problems = []
    for v in re.findall(r"\bvar\.(\w+)", no_comments):
        if v not in variables:
            problems.append(f"var.{v} is not declared")
    for v in re.findall(r"\blocal\.(\w+)", no_comments):
        if v not in locals_:
            problems.append(f"local.{v} is not declared")
    for typ, name in re.findall(r"\bdata\.(\w+)\.(\w+)", no_comments):
        if (typ, name) not in datas:
            problems.append(f"data.{typ}.{name} is not declared")
    stripped = re.sub(r"\bdata\.\w+\.\w+", "", no_comments)
    for typ, name in re.findall(r"\b((?:aws|random|archive)_\w+)\.(\w+)", stripped):
        if (typ, name) not in resources:
            problems.append(f"{typ}.{name} is not declared")
    return problems


def test_student_stack_references():
    assert check(os.path.join(ROOT, "terraform")) == []


def test_central_stack_references():
    assert check(os.path.join(ROOT, "central")) == []


# ------------------------------------------------- personal-account mode (terraform/iam.tf)

def _read(*parts):
    with open(os.path.join(ROOT, *parts)) as f:
        return f.read()


def test_lab_mode_is_the_default_and_personal_resources_exist_only_in_personal_mode():
    variables = _read("terraform", "variables.tf")
    m = re.search(r'(?ms)^variable\s+"use_lab_role"\s*\{(.*?)^\}', variables)
    assert m and re.search(r"default\s*=\s*true", m.group(1))
    iam = _read("terraform", "iam.tf")
    blocks = re.findall(r'(?ms)^resource\s+"(\w+)"\s+"(\w+)"\s*\{(.*?)^\}', iam)
    assert blocks
    for typ, name, body in blocks:
        assert re.search(r"count\s*=\s*var\.use_lab_role \? 0 : 1", body), f"{typ}.{name} must exist only in personal mode"


def test_every_function_gets_its_role_through_the_switch():
    main = _read("terraform", "main.tf")
    functions = re.findall(r'(?m)^resource\s+"aws_lambda_function"', main)
    assert len(functions) == 5  # api, generator, collector, bucket manager, seeder
    assert len(re.findall(r"role\s*=\s*local\.fn_role_arn", main)) == len(functions)
    assert "role             = local.lab_role_arn" not in main
    assert "iam_instance_profile        = local.vm_profile" in main


# What each call in the Lambda code needs, so that the personal-mode policies cannot silently miss one.
NEEDS = {
    "batch_writer": "dynamodb:BatchWriteItem", "get_item": "dynamodb:GetItem", "batch_get_item": "dynamodb:BatchGetItem", "put_item": "dynamodb:PutItem",
    "update_item": "dynamodb:UpdateItem", "delete_item": "dynamodb:DeleteItem", "query": "dynamodb:Query",
    "scan": "dynamodb:Scan", "put_object": "s3:PutObject", "create_bucket": "s3:CreateBucket",
    "list_objects_v2": "s3:ListBucket", "delete_objects": "s3:DeleteObject", "delete_bucket": "s3:DeleteBucket",
    "describe_instances": "ec2:DescribeInstances", "describe_instance_types": "ec2:DescribeInstanceTypes",
    "describe_volumes": "ec2:DescribeVolumes", "describe_images": "ec2:DescribeImages",
    "start_instances": "ec2:StartInstances", "stop_instances": "ec2:StopInstances",
    "get_metric_data": "cloudwatch:GetMetricData", "get_cost_and_usage": "ce:GetCostAndUsage",
}


def _methods_used(*files):
    used = set()
    for name in files:
        text = re.sub(r"(?m)#.*$", "", _read("lambda", name))
        used |= {m for m in re.findall(r"\.(\w+)\(", text) if m in NEEDS}
    return used


def test_function_policy_covers_every_aws_call_the_functions_make():
    iam = _read("terraform", "iam.tf")
    fn_policy = re.search(r'(?ms)^resource "aws_iam_role_policy" "fn".*?^\}', iam).group(0)
    used = _methods_used("app.py", "bucket_mgr.py", "collect.py", "gen.py", "state.py", "encyclopedia.py", "seed.py")
    assert used  # the scan found something
    missing = sorted(NEEDS[m] for m in used if f'"{NEEDS[m]}"' not in fn_policy)
    assert missing == []


def test_vm_policy_covers_what_the_driver_does():
    iam = _read("terraform", "iam.tf")
    vm_policy = re.search(r'(?ms)^resource "aws_iam_role_policy" "vm".*?^\}', iam).group(0)
    used = _methods_used("state.py", "driver.py")
    missing = sorted(NEEDS[m] for m in used if f'"{NEEDS[m]}"' not in vm_policy)
    assert missing == []
    assert '"lambda:GetFunction"' in vm_policy  # fetch.sh in vm_bootstrap.sh.tftpl calls aws lambda get-function
    assert "get-function" in _read("terraform", "vm_bootstrap.sh.tftpl")
