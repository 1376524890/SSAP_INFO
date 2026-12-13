"""Add a request budget and observable counts to the Dify 1.20.0 roster runtime."""
import importlib.util
from pathlib import Path
import sys


def replace(path, old, new):
    source = path.read_text(encoding="utf-8")
    if source.count(old) != 1:
        raise SystemExit(f"{path.name}: Dify 1.20.0 source signature differs")
    updated = source.replace(old, new)
    compile(updated, str(path), "exec")
    path.write_text(updated, encoding="utf-8")


INFO_NODE = "ssap_material_information"


def patch(package, component, workflow_entry):
    protocol = package / "protocol/schemas.py"
    start = "    prompt_tokens: int = 0\n    prompt_unit_price: Decimal = Decimal(0)"
    replace(protocol, start, "    model_rounds: int | None = None\n    llm_calls: int | None = None\n" + start)
    if component == "api":
        replace(workflow_entry,
                "        limits_layer = ExecutionLimitsLayer(\n"
                "            max_steps=dify_config.WORKFLOW_MAX_EXECUTION_STEPS, max_time=dify_config.WORKFLOW_MAX_EXECUTION_TIME\n"
                "        )",
                f"        material_workflow = any(node.get('id') == {INFO_NODE!r} for node in graph_config.get('nodes', ()))\n"
                "        limits_layer = ExecutionLimitsLayer(\n"
                "            max_steps=dify_config.WORKFLOW_MAX_EXECUTION_STEPS,\n"
                "            max_time=min(120, dify_config.WORKFLOW_MAX_EXECUTION_TIME) if material_workflow\n"
                "            else dify_config.WORKFLOW_MAX_EXECUTION_TIME,\n"
                "        )")
        return

    model = package / "adapters/llm/model.py"
    replace(model, "    _accumulated_usage: LLMUsage | None", """    llm_calls: int = field(default=0, init=False)
    _accumulated_usage: LLMUsage | None""")
    replace(model, "            return self.dify_provider.client.iter_llm_result_chunks(",
            "            self.llm_calls += 1\n            return self.dify_provider.client.iter_llm_result_chunks(")

    runner = package / "runtime/runner.py"
    replace(runner, "import logging", "import logging\nimport os")
    replace(runner, "_MAX_AGENT_STEPS_PER_RUN = 500",
            '_MAX_AGENT_STEPS_PER_RUN = 500\n'
            '_MATERIAL_AGENT_ROUNDS = int(os.environ.get("SSAP_AGENT_MAX_ROUNDS", "12"))\n'
            'if _MATERIAL_AGENT_ROUNDS < 1:\n    raise ValueError("SSAP_AGENT_MAX_ROUNDS must be positive")')
    replace(runner, "        timeout = asyncio.timeout(self.run_timeout_seconds)",
            f"        material_run = execution_context.node_id == {INFO_NODE!r}\n"
            "        request_limit = _MATERIAL_AGENT_ROUNDS if material_run else _MAX_AGENT_STEPS_PER_RUN\n"
            "        run_timeout_seconds = min(self.run_timeout_seconds, 95) if material_run else self.run_timeout_seconds\n"
            "        if execution_context.node_id == 'wall_agent':\n"
            "            request_limit = 8\n"
            "            run_timeout_seconds = min(self.run_timeout_seconds, 270)\n"
            "        run_usage = RunUsage()\n        timeout = asyncio.timeout(run_timeout_seconds)")
    replace(runner, "                            usage_limits=UsageLimits(request_limit=_MAX_AGENT_STEPS_PER_RUN),",
            "                            usage=run_usage,\n"
            "                            usage_limits=UsageLimits(request_limit=request_limit),")
    replace(runner, "{self.run_timeout_seconds:g} seconds", "{run_timeout_seconds:g} seconds")
    replace(runner, "            if isinstance(model, _HasAccumulatedUsage):\n"
            "                usage = _serialize_agent_usage(model.accumulated_usage)\n"
            "                if usage is not None:\n                    self._terminal_usage = usage",
            """            usage = self._terminal_usage
            if isinstance(model, _HasAccumulatedUsage):
                usage = _serialize_agent_usage(model.accumulated_usage) or usage
            self._terminal_usage = (usage or AgentRunUsage()).model_copy(update={
                "model_rounds": run_usage.requests,
                "llm_calls": getattr(model, "llm_calls", None),
            })""")


if __name__ == "__main__":
    check = sys.argv[1].startswith("check-")
    component = sys.argv[1].removeprefix("check-")
    if component not in ("api", "backend"):
        raise SystemExit("Specify api or backend")
    if len(sys.argv) >= 3:
        package = Path(sys.argv[2])
    else:
        spec = importlib.util.find_spec("dify_agent")
        if not spec or not spec.origin:
            raise SystemExit("dify_agent is missing")
        package = Path(spec.origin).parent
    workflow_entry = Path(sys.argv[3] if len(sys.argv) > 3 else "/app/api/core/workflow/workflow_entry.py")
    if check:
        source = (workflow_entry if component == "api" else package / "runtime/runner.py").read_text(encoding="utf-8")
        required = (INFO_NODE, "max_time=min(120,") if component == "api" else (
            "execution_context.node_id == 'wall_agent'", "request_limit = 8",
            "min(self.run_timeout_seconds, 270)", "UsageLimits(request_limit=request_limit)",
            "usage=run_usage", "asyncio.timeout(run_timeout_seconds)")
        if any(signature not in source for signature in required):
            raise SystemExit("Dify runtime limits missing")
    else:
        patch(package, component, workflow_entry)
