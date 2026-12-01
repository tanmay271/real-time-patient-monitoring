"""Acceptance tests for AUT-02 callback and logout URLs."""

import re
from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_PATH = REPO_ROOT / "infra" / "template.yaml"

CLOUDFRONT_URL = {"Fn::Sub": "https://${FrontendDistribution.DomainName}/"}
LOCALHOST_URL = "http://localhost:5173/"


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


def _client_properties():
    text = TEMPLATE_PATH.read_text(encoding="utf-8")
    template = yaml.load(text, Loader=_CfnTagLoader)
    return template["Resources"]["UserPoolClient"]["Properties"]


def test_callback_urls_cover_cloudfront_and_localhost():
    urls = _client_properties()["CallbackURLs"]
    assert CLOUDFRONT_URL in urls
    assert LOCALHOST_URL in urls
    assert len(urls) == 2


def test_logout_urls_cover_cloudfront_and_localhost():
    urls = _client_properties()["LogoutURLs"]
    assert CLOUDFRONT_URL in urls
    assert LOCALHOST_URL in urls
    assert len(urls) == 2


def test_no_wildcard_urls():
    properties = _client_properties()
    for key in ("CallbackURLs", "LogoutURLs"):
        for url in properties[key]:
            text = url["Fn::Sub"] if isinstance(url, dict) else url
            assert "*" not in text


def test_oauth_code_flow_enabled_without_implicit_or_secret():
    properties = _client_properties()
    assert properties["AllowedOAuthFlowsUserPoolClient"] is True
    assert properties["AllowedOAuthFlows"] == ["code"]
    assert properties["SupportedIdentityProviders"] == ["COGNITO"]
    assert set(properties["AllowedOAuthScopes"]) == {"openid", "email"}
    assert properties["GenerateSecret"] is False


def test_no_distribution_hostname_committed():
    pattern = re.compile(r"\b[a-z0-9]{10,}\.cloudfront\.net\b")
    for path in (
        TEMPLATE_PATH,
        REPO_ROOT / "infra" / "README.md",
        REPO_ROOT / "README.md",
    ):
        assert not pattern.search(path.read_text(encoding="utf-8")), path
