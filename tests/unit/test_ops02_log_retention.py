"""Acceptance tests for OPS-02 CloudWatch log retention."""

from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_PATH = REPO_ROOT / "infra" / "template.yaml"
README_PATH = REPO_ROOT / "infra" / "README.md"


class _CfnTagLoader(yaml.SafeLoader):
    """Load CloudFormation intrinsic tags as ordinary dictionaries."""


def _construct_cfn_tag(loader, tag_suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node)
    else:
        value = loader.construct_mapping(node)

    return {f"Fn::{tag_suffix}": value}


_CfnTagLoader.add_multi_constructor("!", _construct_cfn_tag)


def load_template():
    text = TEMPLATE_PATH.read_text(encoding="utf-8")
    return yaml.load(text, Loader=_CfnTagLoader)


def test_every_lambda_has_a_seven_day_log_group():
    resources = load_template()["Resources"]

    function_names = {
        resource["Properties"]["FunctionName"]["Fn::Sub"]
        for resource in resources.values()
        if resource["Type"] == "AWS::Serverless::Function"
    }

    lambda_log_groups = {}
    for resource in resources.values():
        if resource["Type"] != "AWS::Logs::LogGroup":
            continue

        properties = resource["Properties"]
        log_group_name = properties["LogGroupName"]["Fn::Sub"]

        if log_group_name.startswith("/aws/lambda/"):
            lambda_log_groups[log_group_name] = properties["RetentionInDays"]

    expected = {
        f"/aws/lambda/{function_name}": 7
        for function_name in function_names
    }

    assert lambda_log_groups == expected


def test_readme_documents_stack_managed_log_groups():
    text = README_PATH.read_text(encoding="utf-8").lower()

    assert "seven-day retention" in text
    assert "stack-managed" in text
    assert "sam delete" in text