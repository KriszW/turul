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
        httpx, "AsyncHTTPTransport", lambda *, trust_env: httpx.MockTransport(respond)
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
