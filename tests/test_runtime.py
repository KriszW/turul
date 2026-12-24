import hashlib
import json
import logging

import httpx
import pytest

from turul.providers import ProviderError, fetch, runtime

BASE = "https://runtime.test/root"
TOKEN = "delegated-access"


@pytest.fixture
def api(monkeypatch):
    calls, replies = [], []

    def respond(request):
        calls.append(request)
        assert str(request.url).startswith(BASE + "/")
        reply = replies.pop(0)
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)

    monkeypatch.setattr(
        httpx, "AsyncHTTPTransport", lambda *, trust_env, verify: httpx.MockTransport(respond)
    )
    return calls, replies


def obj(name, **spec):
    return {
        "metadata": {"name": name, "namespace": "shop", "resourceVersion": "17"},
        "spec": spec,
    }


async def test_services_select_pod_templates_not_workload_names(api):
    calls, replies = api
    service = obj("public", selector={"app": "cart", "color": "green"})
    services = [
        service,
        obj("cart", selector={"app": "cart", "color": "blue"}),
        obj("empty", selector={}),
        obj("manual"),
        obj("external", type="ExternalName", selector={"app": "cart"}),
    ]
    labels = {"app": "cart", "color": "green", "private": "discard"}
    container = {"image": "app:v2", "env": [{"name": "private", "value": "discard"}]}
    template = {"metadata": {"labels": labels}, "spec": {"containers": [container]}}
    deployment = obj("cart", template=template, replicas=2)
    deployment["metadata"]["labels"] = {"app": "other"}
    deployment["status"] = {"readyReplicas": 1}
    replies.extend(
        [
            {"items": services, "metadata": {"continue": "untrusted"}},
            {"items": [deployment]},
        ]
    )

    result = await fetch("kubernetes", BASE, {"namespace": "shop"}, TOKEN)
    assert result == {
        "sensitive": True,
        "facts": [
            {
                "namespace": "shop",
                "workload": "deployments",
                "name": "cart",
                "resource_version": "17",
                "images": ["app:v2"],
                "desired": 2,
                "ready": 1,
                "selector_matches": [{"service": "public", "resource_version": "17"}],
                "more_services": True,
            }
        ],
    }
    assert [req.url.path for req in calls] == [
        "/root/api/v1/namespaces/shop/services",
        "/root/apis/apps/v1/namespaces/shop/deployments",
    ]
    for req in calls:
        assert req.method == "GET" and req.url.params["limit"] == str(runtime.MAX_FACTS)
        assert req.headers["Authorization"] == f"Bearer {TOKEN}"


async def test_kubernetes_denial_recovery_and_unmatched_workload(api):
    calls, replies = api
    options = {"namespace": "shop", "workload": "daemonsets"}
    template = {"metadata": {}, "spec": {"containers": [{"image": "monitor"}]}}
    daemon = obj("monitor", template=template)
    daemon["status"] = {"desiredNumberScheduled": 2, "numberReady": 0}
    replies.extend(
        [
            {"items": [obj("stale", selector={"app": "monitor"})]},
            httpx.Response(403, text=TOKEN),
            {"items": []},
            {"items": [daemon]},
        ]
    )
    with pytest.raises(ProviderError, match="403"):
        await fetch("kubernetes", BASE, options, TOKEN)
    result = await fetch("kubernetes", BASE, options, "fresh")
    assert calls[-1].url.path.endswith("/daemonsets")
    assert calls[-1].headers["Authorization"] == "Bearer fresh"
    fact = result["facts"][0]
    assert fact["selector_matches"] == [] and fact["ready"] == 0 and fact["desired"] == 2


async def test_kubernetes_rejects_other_namespaces_and_duplicates(api):
    calls, replies = api
    service = obj("public", selector={"app": "cart"})
    other = obj("private")
    other["metadata"]["namespace"] = "elsewhere"
    for items in [[service, other], [service, service]]:
        replies.append({"items": items})
        with pytest.raises(ProviderError):
            await fetch("kubernetes", BASE, {"namespace": "shop"}, TOKEN)
    assert len(calls) == 2


AZURE = {"subscription": "00000000-0000-0000-0000-000000000001", "resource_group": "shop"}
GROUP = f"/subscriptions/{AZURE['subscription']}/resourceGroups/shop"
GCP = {"project_number": "12345678"}
AWS = {"account_id": "123456789012", "region": "us-west-2"}


async def test_azure_inventory_uses_only_the_selected_resource_group(api):
    calls, replies = api
    resource_id = GROUP + "/providers/Microsoft.Web/sites/cart"
    resource = {
        "id": resource_id,
        "type": "Microsoft.Web/sites",
        "location": "eastus",
        "provisioningState": "Succeeded",
        "tags": {"private": "discard"},
    }
    replies.append({"value": [resource], "nextLink": "https://elsewhere.test/"})
    result = await fetch("azure", BASE, AZURE, TOKEN)
    assert result == {
        "sensitive": True,
        "facts": [
            {
                "scope": GROUP,
                "id": resource_id,
                "type": "Microsoft.Web/sites",
                "location": "eastus",
                "state": "Succeeded",
            }
        ],
    }
    (request,) = calls
    assert request.method == "GET" and request.url.path == "/root" + GROUP + "/resources"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert dict(request.url.params) == {
        "api-version": "2021-04-01",
        "$top": "100",
        "$expand": "provisioningState",
    }


async def test_gcp_cloud_asset_inventory_is_project_scoped(api):
    calls, replies = api
    name = "//compute.googleapis.com/projects/shop/zones/us-west1-a/instances/cart"
    asset = {
        "name": name,
        "assetType": "compute.googleapis.com/Instance",
        "project": "projects/12345678",
        "state": "RUNNING",
        "description": "discard",
    }
    replies.extend([{"results": [asset], "nextPageToken": "opaque"}, {}])
    result = await fetch("gcp", BASE, GCP, TOKEN)
    assert result == {
        "sensitive": True,
        "facts": [
            {
                "scope": asset["project"],
                "id": name,
                "type": asset["assetType"],
                "location": None,
                "state": "RUNNING",
            }
        ],
    }
    (request,) = calls
    assert request.method == "GET"
    assert request.url.path == "/root/v1/projects/12345678:searchAllResources"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert dict(request.url.params) == {
        "pageSize": "100",
        "readMask": "name,assetType,project,location,state",
    }
    assert (await fetch("gcp", BASE, GCP, TOKEN))["facts"] == []


def session():
    return json.dumps(
        {"AccessKeyId": "SyntheticID", "SecretAccessKey": "not-a-key", "SessionToken": TOKEN}
    )


async def test_aws_signed_resource_explorer_search(api, monkeypatch, caplog):
    calls, replies = api
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "ambient")
    arn = "arn:aws:ec2:us-west-2:123456789012:instance/i-example"
    resource = {
        "Arn": arn,
        "Region": "us-west-2",
        "OwningAccountId": "123456789012",
        "ResourceType": "ec2:instance",
        "Properties": [{"Data": "discard"}],
    }
    replies.append({"Resources": [resource], "NextToken": "opaque"})
    with caplog.at_level(logging.DEBUG):
        result = await fetch("aws", BASE, AWS, session())
    assert result == {
        "sensitive": True,
        "facts": [
            {
                "scope": AWS["account_id"],
                "id": arn,
                "type": "ec2:instance",
                "location": "us-west-2",
                "state": None,
            }
        ],
    }
    (request,) = calls
    assert request.method == "POST" and request.url.path == "/root/Search"
    assert json.loads(request.content) == {
        "MaxResults": 100,
        "QueryString": "accountid:123456789012 region:us-west-2",
    }
    headers = request.headers
    assert headers["Content-Type"] == "application/json"
    assert headers["X-Amz-Security-Token"] == TOKEN
    assert headers["X-Amz-Content-Sha256"] == hashlib.sha256(request.content).hexdigest()
    assert headers["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=SyntheticID/")
    assert "/us-west-2/resource-explorer-2/aws4_request" in headers["Authorization"]
    assert "not-a-key" not in str(headers)
    assert TOKEN not in caplog.text and "not-a-key" not in caplog.text


async def test_cloud_scope_mismatches_abort_the_result(api):
    _, replies = api
    item = {"id": GROUP + "/providers/Microsoft.Web/sites/cart", "type": "Microsoft.Web/sites"}
    replies.append({"value": [item, {**item, "id": item["id"].replace("shop", "shop2")}]})
    with pytest.raises(ProviderError, match="scope"):
        await fetch("azure", BASE, AZURE, TOKEN)
    replies.append({"results": [{"project": "projects/999"}]})
    with pytest.raises(ProviderError, match="scope"):
        await fetch("gcp", BASE, GCP, TOKEN)
    replies.append(
        {
            "Resources": [
                {
                    "Arn": "arn:aws:ec2:us-west-2:999999999999:instance/i-example",
                    "Region": "us-west-2",
                    "OwningAccountId": "123456789012",
                }
            ]
        }
    )
    with pytest.raises(ProviderError, match="scope"):
        await fetch("aws", BASE, AWS, session())


async def test_invalid_scope_and_missing_session_never_connect(api, monkeypatch):
    calls, _ = api
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "ambient")
    for kind, options in [
        ("kubernetes", {"namespace": "shop", "workload": "secrets"}),
        ("kubernetes", {"namespace": "../shop"}),
        ("azure", {**AZURE, "resource_group": "../subscriptions"}),
        ("gcp", {"project_number": "*"}),
        ("aws", AWS),
    ]:
        with pytest.raises(ProviderError) as failure:
            await fetch(kind, BASE, options, TOKEN)
        assert TOKEN not in str(failure.value)
    with pytest.raises(ProviderError, match="options"):
        await fetch("aws", BASE, {**AWS, "region": "us-west-2 region:global"}, session())
    assert not calls


async def test_cloud_rejects_oversized_and_duplicate_pages(api):
    _, replies = api
    asset = {
        "name": "//example/resource",
        "assetType": "example/Test",
        "project": "projects/12345678",
    }
    replies.extend([{"results": [asset] * 101}, {"results": [asset, asset]}])
    with pytest.raises(ProviderError, match="page"):
        await fetch("gcp", BASE, GCP, TOKEN)
    with pytest.raises(ProviderError, match="Duplicate"):
        await fetch("gcp", BASE, GCP, TOKEN)
