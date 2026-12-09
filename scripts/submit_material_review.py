"""Send a registered source document to the deployed Dify information workflow."""
import argparse
import ipaddress
import json
from pathlib import Path
import socket
import sys
from urllib.parse import urlsplit

from dify_deploy import DeploymentError, Http, origin, private_json

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from campus_intake import IntakeRejected, IntakeTimedOut, IntakeUnavailable, run_workflow
from campus_version_governance import comparison, ticket_decision
from campus_version_payload import ticket_payload


def _is_local(address):
    """A container-only alias resolves to loopback when it really is this host."""
    return any(ipaddress.ip_address(address) in ipaddress.ip_network(network)
               for network in ("127.0.0.0/8", "::1/128"))


def service_origin(config, console):
    """The Dify Service API origin this host can actually reach.

    ``service_url`` is the Dify network alias the platform container uses (``http://api:5001``). From
    the host it either does not resolve or resolves to an unrelated machine through the resolver's
    search domain, and a bearer token must never be sent there. The Console origin serves the same
    Service API, so prefer a ``service_url`` that is reachable and otherwise use it.
    """
    candidate = origin(config.get("service_url", console), allow_private_http=True)
    if candidate == console:
        return console
    # Resolve only, never connect: a bare container alias can resolve to an unrelated machine
    # through the resolver's search domain, and no bearer token may be sent there.
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(urlsplit(candidate).hostname, None)}
    except OSError:
        return console
    return candidate if any(_is_local(address) for address in addresses) else console


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("intake", type=Path)
    args = parser.parse_args()

    config_file = args.config.resolve()
    config = private_json(config_file)
    state = private_json(config_file.with_name(config_file.name + ".state.json"))
    console = origin(config["console_url"])
    if state["target"] != [console, config["workspace_id"].lower()]:
        raise SystemExit("部署状态与配置的 Dify 工作区不符。")
    service_url = service_origin(config, console) + "/v1"
    platform = Http(origin(config.get("platform_test_url", "http://localhost:8080"), allow_private_http=True))
    bearer = {"Authorization": "Bearer " + state["ingest_token"]}
    data = json.loads(args.intake.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SystemExit("资料提交文件必须是 JSON 对象。")
    timed_out = False
    try:
        ticket_id, created, run_id, metrics = run_workflow(
            data, service_url=service_url, api_key=state["keys"]["ingest-workflow"]["token"],
        )
    except IntakeRejected as error:
        raise SystemExit(f"{error.code}：{error}。Dify 运行 {error.run_id}") from None
    except IntakeUnavailable as error:
        raise SystemExit(f"service_unreachable：{error}。请联系管理员。") from None
    except IntakeTimedOut as error:
        from urllib.parse import urlencode
        from uuid import uuid4
        from campus_material_review import RunMetrics

        query = urlencode(dict(source_id=data["source_id"], document=data["document"], version=data["version"],
                               position=data.get("position", "")))
        run_id = error.run_id or f"timeout:{uuid4()}"
        metrics = RunMetrics.model_validate(error.metrics)
        try:
            _, _, lookup = platform.request("GET", "/api/dify/ingest/check?" + query, headers=bearer)
            evidence = comparison(data, lookup)
            _, _, receipt = platform.request("POST", "/api/dify/ingest/tickets", ticket_payload(
                data, ticket_decision(evidence, lookup["today"]), {}, run_id,
                failure="信息 Agent 运行超时，请核对并补充资料字段",
            ), headers=bearer)
        except DeploymentError as cause:
            raise SystemExit(f"workflow_timeout：无法保留审核工单。{cause}") from None
        ticket_id, created = receipt["ticket_id"], receipt["created"]
        timed_out = True

    try:
        _, _, status = platform.request("POST", f"/api/dify/ingest/tickets/{ticket_id}/runtime", {
            "source_id": data["source_id"], "document": data["document"], "version": data["version"],
            "run_id": run_id, "metrics": metrics.model_dump(exclude_none=True),
        }, headers=bearer) if created else (None, None, {})
    except DeploymentError as error:
        raise SystemExit(f"工单 {ticket_id} 已创建，运行指标写入失败。{error}") from None
    code = "workflow_timeout" if timed_out or metrics.timed_out else (
        "extraction_incomplete" if status.get("extraction_ok") is False else "accepted")
    print(json.dumps(dict(ticket_id=ticket_id, created=created, run_id=run_id, code=code,
                          metrics=metrics.model_dump(exclude_none=True)), ensure_ascii=False))
    if code == "workflow_timeout":
        raise SystemExit("资料整理运行超时。请打开审核工单核对资料，或稍后重试。")


if __name__ == "__main__":
    main()
