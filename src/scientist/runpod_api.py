"""Small, fixed-origin Runpod v2 client and Secure Cloud quote calculation."""

import json
import math
import re
import tomllib
from decimal import ROUND_CEILING, Decimal
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .runner import RunnerError


class RunpodError(RunnerError):
    code = "runpod_error"


def require(condition, message):
    if not condition:
        raise RunpodError(message)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Client:
    def __init__(self, token):
        self._token = token
        self._opener = build_opener(ProxyHandler({}), _NoRedirect())

    def request(self, path, *, method="GET", body=None, key=None, missing_ok=False):
        require(self._token and re.fullmatch(r"[!-~]+", self._token), "Set RUNPOD_API_KEY")
        headers = {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}
        if key:
            headers["Idempotency-Key"] = key
        request = Request(
            "https://api.runpod.io/v2" + path,
            headers=headers,
            data=json.dumps(body, sort_keys=True).encode() if body is not None else None,
            method=method,
        )
        try:
            with self._opener.open(request, timeout=20) as response:
                if method == "DELETE":
                    require(response.status == 204, "Unconfirmed Pod deletion")
                    return None
                data = response.read(2_000_001)
                require(len(data) <= 2_000_000, "Oversized Runpod response")
                result = json.loads(data)
                require(isinstance(result, dict), "Invalid Runpod response")
                return result
        except HTTPError as exc:
            exc.close()
            if exc.code == 404 and missing_ok and method == "GET":
                return None
            raise RunpodError(f"Runpod {method} failed (HTTP {exc.code})") from None
        except (OSError, HTTPException, ValueError, RecursionError):
            raise RunpodError(f"Runpod {method} failed or returned invalid data") from None


class Policy(BaseModel):
    """Controller input only. Never load defaults from the research repository."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    image: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._:/@-]+$")
    data_center: str = Field(pattern=r"^[A-Z0-9-]+$")
    identity: str
    disk_gb: int = Field(gt=0)
    volume_gb: int = Field(gt=0)
    minutes: int = Field(ge=5, le=1440)
    max_hourly_usd: float = Field(gt=0)
    # Provider SKUs may differ from the exact name checked by nvidia-smi.
    gpu_names: dict[str, str] = {}


def read_policy(path: Path) -> Policy:
    try:
        return Policy.model_validate(tomllib.loads(path.read_text()))
    except (OSError, ValueError, ValidationError):
        raise RunpodError("Invalid controller policy. See docs/runpod.md") from None


def _rate(value):
    require(
        type(value) in (int, float) and math.isfinite(value) and value >= 0,
        "Missing or invalid Runpod price",
    )
    return Decimal(str(value))


def _usd(number):
    return str(number.quantize(Decimal("0.000001"), rounding=ROUND_CEILING))


def quote(api, policy, requirements):
    count = requirements["required_gpu_count"]
    resources = requirements["resources"]
    require(type(count) is int and count > 0, "CPU-only jobs cannot rent GPUs")
    require(
        policy.volume_gb * 10**9 >= resources["min_disk_gib"] * 2**30,
        "Provision more volume_gb for min_disk_gib and working space",
    )
    placement = {"count": count}
    if cores := resources["min_cpu_cores"]:
        placement["minVcpuCountPerGpu"] = math.ceil(cores / count)
    if ram := resources["min_ram_gib"]:
        placement["minRamPerGpu"] = math.ceil(ram * 2**30 / 10**9 / count)
    dc = api.request("/catalog/datacenters/" + policy.data_center)
    require(dc["id"] == policy.data_center, "Unexpected data center")
    storage = dc["podDiskPrice"]
    running = (
        policy.disk_gb * _rate(storage["containerDiskPerGbMonth"])
        + policy.volume_gb * _rate(storage["volumeDiskRunningPerGbMonth"])
    ) / 720
    stopped = policy.volume_gb * _rate(storage["volumeDiskStoppedPerGbMonth"])
    params = urlencode(dict(include="AVAILABILITY", product="POD", cloud="SECURE", **placement))
    catalog = api.request("/catalog/gpus?" + params)
    allowed = {name.casefold() for name in resources["gpu_models"]}
    offers = []
    for gpu in catalog["gpus"]:
        sku = gpu["id"]
        model = policy.gpu_names.get(sku, sku)
        if (
            gpu["manufacturer"] != "NVIDIA"
            or gpu["secure"] is not True
            or gpu["maxCount"]["secure"] < count
            or gpu["memory"] < resources["min_vram_gib"]
            or (allowed and model.casefold() not in allowed)
            or not any(
                center["id"] == policy.data_center
                and center["availability"] in {"LOW", "MEDIUM", "HIGH"}
                for center in gpu.get("dataCenters", [])
            )
        ):
            continue
        compute = count * _rate(gpu["price"]["secure"])
        hourly = compute + running
        if compute > 0 and hourly <= Decimal(str(policy.max_hourly_usd)):
            offers.append(
                {
                    "gpu": {"id": sku, **placement},
                    "model": model,
                    "memory_gb": gpu["memory"],
                    "compute_hourly_usd": str(compute),
                    "estimated_hourly_usd": _usd(hourly),
                    "estimated_window_usd": _usd(hourly * policy.minutes / 60),
                    "stopped_storage_monthly_usd": _usd(stopped),
                }
            )
    require(offers, "No matching Secure Cloud GPU within the reviewed hourly limit")
    return sorted(offers, key=lambda o: (Decimal(o["estimated_hourly_usd"]), o["gpu"]["id"]))
