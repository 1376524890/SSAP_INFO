"""Send a registered source document to the deployed Dify information workflow."""
import argparse
import ipaddress
import json
from pathlib import Path
import socket
from urllib.parse import urlsplit

from dify_deploy import DeploymentError, Http, origin, private_json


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
    service = Http(service_origin(config, console) + "/v1")
    data = json.loads(args.intake.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SystemExit("资料提交文件必须是 JSON 对象。")
    try:
        _, _, result = service.request("POST", "/workflows/run", {
            "inputs": {"intake": json.dumps(data, ensure_ascii=False)},
            "response_mode": "blocking",
            "user": "ssap-material-intake",
        }, headers={"Authorization": "Bearer " + state["keys"]["ingest-workflow"]["token"]}, timeout=300)
    except DeploymentError:
        raise SystemExit("Dify 资料提单请求失败，请核查工作流运行记录及部署配置。") from None
    receipt = result["data"]
    run_id = result.get("workflow_run_id") or receipt["id"]
    if receipt["status"] != "succeeded":
        raise SystemExit(f"资料工作流未完成。Dify 运行 ID {run_id}")
    output = receipt["outputs"]
    if not isinstance(output.get("ticket_id"), str) or type(output.get("created")) is not bool:
        raise SystemExit(f"资料工作流返回无效工单。Dify 运行 ID {run_id}")
    print(json.dumps(dict(ticket_id=output["ticket_id"], created=output["created"], run_id=run_id)))


if __name__ == "__main__":
    main()
