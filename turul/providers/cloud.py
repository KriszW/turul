"""Scoped, metadata-only cloud inventory from AWS, Azure and Google Cloud."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Iterable
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit
from xml.etree import ElementTree

from pydantic import Field

from ..contracts import AwsCredential, Fact
from ..errors import Denied, Unavailable
from .sdk import (
    FactProvider,
    FactQuery,
    HttpOptions,
    Options,
    Transport,
    items,
    need,
    pick,
    register,
)

MAX_RESOURCES = 2000


def sign(
    credential: AwsCredential,
    service: str,
    region: str,
    url: str,
    headers: dict[str, str],
    body: bytes,
    now: datetime,
) -> dict[str, str]:
    """AWS Signature Version 4 for a POST to the root path."""
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    day = stamp[:8]
    signed = {key.lower(): value.strip() for key, value in headers.items()} | {
        "host": urlsplit(url).netloc,
        "x-amz-date": stamp,
        "x-amz-security-token": credential.session_token.get_secret_value(),
    }
    names = ";".join(sorted(signed))
    canonical = "\n".join(
        ["POST", "/", ""]
        + [f"{key}:{signed[key]}" for key in sorted(signed)]
        + ["", names, hashlib.sha256(body).hexdigest()]
    )
    scope = f"{day}/{region}/{service}/aws4_request"
    text = f"AWS4-HMAC-SHA256\n{stamp}\n{scope}\n{hashlib.sha256(canonical.encode()).hexdigest()}"
    key = ("AWS4" + credential.secret_access_key.get_secret_value()).encode()
    for part in (day, region, service, "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    signature = hmac.new(key, text.encode(), hashlib.sha256).hexdigest()
    signed["authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={credential.access_key_id}/{scope}, "
        f"SignedHeaders={names}, Signature={signature}"
    )
    signed.pop("host")
    return signed


class AwsOptions(Options):
    account_id: str = Field(pattern=r"^\d{12}$")
    region: str = Field(pattern=r"^[a-z]{2}(-[a-z]+)+-\d$")
    tags: dict[str, list[str]] = Field(min_length=1, max_length=10)
    sts_endpoint: str | None = None
    tagging_endpoint: str | None = None

    @property
    def sts(self) -> str:
        return self.sts_endpoint or f"https://sts.{self.region}.amazonaws.com"

    @property
    def tagging(self) -> str:
        return self.tagging_endpoint or f"https://tagging.{self.region}.amazonaws.com"


@register
class Aws(FactProvider):
    """Tagged resources in one account and region. Untagged resources are not listed."""

    kind = "aws"
    family = "cloud"
    accepts = ("aws",)
    options_model = AwsOptions

    @classmethod
    def endpoints(cls, options: Any) -> Iterable[str]:
        return (options.sts, options.tagging)

    def _post(self, service: str, url: str, headers: dict[str, str], body: bytes) -> bytes:
        self.env.check_origin(url)
        credential = self.env.credential
        assert isinstance(credential, AwsCredential)
        signed = sign(credential, service, self.options.region, url, headers, body, self.env.now())
        http = Transport(url, verify=self.env.verify, client=self.env.client)
        return http.request("POST", "/", content=body, headers=signed)[0]

    def check(self) -> None:
        raw = self._post(
            "sts",
            self.options.sts,
            {"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"},
            b"Action=GetCallerIdentity&Version=2011-06-15",
        )
        try:
            root = ElementTree.fromstring(raw)  # noqa: S314
        except ElementTree.ParseError:
            raise Unavailable("AWS returned an unexpected answer") from None
        account = next((node.text for node in root.iter() if node.tag.endswith("Account")), None)
        if account != self.options.account_id:
            raise Denied("the linked AWS session belongs to another account", "wrong_account")

    def facts(self, query: FactQuery) -> list[Fact]:
        self.check()
        found: list[Fact] = []
        token = ""
        while True:
            body = {
                "ResourcesPerPage": 100,
                "TagFilters": [{"Key": k, "Values": v} for k, v in self.options.tags.items()],
                "PaginationToken": token,
            }
            raw = self._post(
                "tagging",
                self.options.tagging,
                {
                    "Content-Type": "application/x-amz-json-1.1",
                    "X-Amz-Target": "ResourceGroupsTaggingAPI_20170126.GetResources",
                },
                json.dumps(body).encode(),
            )
            try:
                answer = json.loads(raw)
            except ValueError:
                raise Unavailable("AWS returned an unexpected answer") from None
            for item in items(answer, "ResourceTagMappingList"):
                arn = need(item, "ResourceARN")
                service = arn.split(":")[2] if arn.count(":") >= 5 else "unknown"
                name = arn.rpartition(":")[2].rpartition("/")[2]
                found.append(self.fact("resource", name, arn, attributes={"service": service}))
            token = str(pick(answer, "PaginationToken", default=""))
            if not token:
                return found
            if len(found) >= MAX_RESOURCES:
                raise Unavailable("the AWS scope matches too many resources")


class AzureOptions(HttpOptions):
    endpoint: str = "https://management.azure.com"
    subscription: str = Field(pattern=r"^[0-9a-fA-F-]{36}$")
    resource_groups: list[str] = Field(min_length=1, max_length=50)


@register
class Azure(FactProvider):
    kind = "azure"
    family = "cloud"
    options_model = AzureOptions

    def check(self) -> None:
        for group in self.options.resource_groups:
            self.http.json(
                f"/subscriptions/{self.options.subscription}/resourcegroups/{group}",
                params={"api-version": "2021-04-01"},
            )

    def facts(self, query: FactQuery) -> list[Fact]:
        groups = ", ".join("'" + g.replace("'", "") + "'" for g in self.options.resource_groups)
        body: dict[str, Any] = {
            "subscriptions": [self.options.subscription],
            "query": f"Resources | where resourceGroup in~ ({groups}) "
            "| project id, name, type, location, resourceGroup | order by id asc",
            "options": {"resultFormat": "objectArray", "$top": 1000},
        }
        found: list[Fact] = []
        while True:
            answer = self.http.post(
                "/providers/Microsoft.ResourceGraph/resources",
                body,
                params={"api-version": "2022-10-01"},
            )
            for item in items(answer, "data"):
                found.append(
                    self.fact(
                        "resource",
                        need(item, "name"),
                        need(item, "id"),
                        attributes={
                            "service": str(pick(item, "type", default="")),
                            "location": str(pick(item, "location", default="")),
                        },
                    )
                )
            token = pick(answer, "$skipToken")
            if not token:
                return found
            if len(found) >= MAX_RESOURCES:
                raise Unavailable("the Azure scope matches too many resources")
            body["options"]["$skipToken"] = token


class GcpOptions(HttpOptions):
    endpoint: str = "https://cloudasset.googleapis.com"
    project: str = Field(pattern=r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
    query: str = Field(default="", max_length=300)
    asset_types: list[str] = Field(default_factory=list, max_length=50)


@register
class Gcp(FactProvider):
    kind = "gcp"
    family = "cloud"
    options_model = GcpOptions

    def _headers(self) -> dict[str, str]:
        return super()._headers() | {"X-Goog-User-Project": self.options.project}

    def _search(self, size: int, token: str | None = None) -> Any:
        params: dict[str, Any] = {
            "pageSize": size,
            "query": self.options.query,
            "assetTypes": self.options.asset_types,
            "readMask": "name,displayName,assetType,location,state",
        }
        if token:
            params["pageToken"] = token
        return self.http.json(
            f"/v1/projects/{self.options.project}:searchAllResources", params=params
        )

    def check(self) -> None:
        self._search(1)

    def facts(self, query: FactQuery) -> list[Fact]:
        found: list[Fact] = []
        token = None
        while True:
            answer = self._search(500, token)
            for item in pick(answer, "results", default=[]):
                name = need(item, "name")
                found.append(
                    self.fact(
                        "resource",
                        str(pick(item, "displayName", default=name.rpartition("/")[2])),
                        name,
                        attributes={
                            "service": str(pick(item, "assetType", default="")),
                            "location": str(pick(item, "location", default="")),
                            "state": str(pick(item, "state", default="")),
                        },
                    )
                )
            token = pick(answer, "nextPageToken")
            if not token:
                return found
            if len(found) >= MAX_RESOURCES:
                raise Unavailable("the Google Cloud scope matches too many resources")
