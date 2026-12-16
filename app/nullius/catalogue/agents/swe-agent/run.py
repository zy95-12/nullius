"""Start SWE-agent v1.1.0 through its public configuration and environment APIs.

Preparation calls its ToolHandler.install without creating a model. Execution
uses the benchmark's upstream configuration and RunSingle, including its normal tool setup.
"""
import os
import importlib.util
from pathlib import Path
import sys
import subprocess
import json
import logging
import shutil
import shlex
from contextlib import contextmanager


def check_tool_python():
    """Refuse an incompatible task interpreter without replacing its environment."""
    result = subprocess.run(
        ["python", "-c", "import json, sys; print(json.dumps(list(sys.version_info[:3])))"],
        check=True, capture_output=True, text=True, timeout=30,
    )
    version = json.loads(result.stdout)
    if tuple(version) < (3, 8):
        raise RuntimeError(
            "SWE-agent's default editor requires tree-sitter==0.21.3 (Python >=3.8); "
            "the task PATH selects Python " + ".".join(map(str, version)) + ". "
            "Nullius will not replace the benchmark's Python environment."
        )


@contextmanager
def tool_staging(root=Path("/root/tools")):
    """Own only preparation's temporary uploads, not installed dependencies."""
    if root.exists() or root.is_symlink():
        raise RuntimeError("SWE-agent preparation requires an unused /root/tools directory")
    try:
        yield
    finally:
        if root.is_symlink():
            root.unlink()
        elif root.exists():
            shutil.rmtree(root)


def main():
    config_path = os.environ.get("SWE_AGENT_CONFIG_PATH", "config/default.yaml")
    if sys.argv[1] == "image":
        if config_path == "config/benchmarks/anthropic_filemap_multilingual.yaml":
            from swerex.deployment.docker import DockerDeployment
            deployment = DockerDeployment(image=sys.argv[2], python_standalone_dir="/root",
                                          logger=logging.getLogger("nullius.swe-image"))
            # The pinned upstream recipe, with its own BASE_IMAGE build argument resolved.
            print(deployment.glibc_dockerfile.replace("ARG BASE_IMAGE", "ARG BASE_IMAGE=" + sys.argv[2], 1))
        return
    # Stdout is the answer: SWE-agent's banner and log, and what it starts, go to stderr.
    answer = os.fdopen(os.dup(1), "w")
    os.dup2(2, 1)
    os.environ["PATH"] = os.environ.get("NULLIUS_TASK_PATH", os.environ["PATH"])
    if shutil.which("python") or config_path == "config/default.yaml":
        check_tool_python()
    os.environ["PIP_CONSTRAINT"] = str(Path(__file__).with_name("tools.constraints.txt"))
    # The pinned checkout is mounted read-only and owned by the host user.
    # Permit GitPython's provenance lookup for this one path, process-locally.
    source = Path(importlib.util.find_spec("sweagent").origin).parent.parent
    index = int(os.environ.get("GIT_CONFIG_COUNT", "0"))
    os.environ.update({"GIT_CONFIG_COUNT": str(index + 1),
                       f"GIT_CONFIG_KEY_{index}": "safe.directory",
                       f"GIT_CONFIG_VALUE_{index}": str(source)})
    import yaml
    from sweagent import REPO_ROOT
    from sweagent.environment.swe_env import EnvironmentConfig, SWEEnv
    from sweagent.tools.tools import ToolConfig, ToolHandler

    config = yaml.safe_load((REPO_ROOT / config_path).read_text())
    # SWE-ReX intentionally starts shells with a fresh environment. Use the
    # upstream tool environment option for pip constraints and preparation's
    # temporary proxy; normal execution receives no proxy variables.
    values = config['agent']['tools'].setdefault('env_variables', {})
    for name in ('PIP_CONSTRAINT', 'HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY',
                 'http_proxy', 'https_proxy', 'no_proxy'):
        if name in os.environ:
            values[name] = os.environ[name]
    # Set the task PATH once, before ToolHandler adds its bundle directories.
    # ToolConfig.env_variables is applied again on reset and would hide them.
    environment = {'deployment': {'type': 'local'},
                   'post_startup_commands': ['export PATH=' + shlex.quote(os.environ['PATH'])]}
    if sys.argv[1] == 'prepare':
        env = SWEEnv.from_config(EnvironmentConfig.model_validate(environment))
        try:
            env.start()
            with tool_staging():
                handler = ToolHandler(ToolConfig.model_validate(config['agent']['tools']))
                handler.install(env)
                # Installation checks before reset; ensure reset kept the tools.
                for command in handler.config.commands:
                    env.communicate('command -v ' + shlex.quote(command.name), check='raise')
        finally:
            env.close()
        return
    from sweagent.run.run_single import RunSingle, RunSingleConfig
    environment['repo'] = {'type': 'preexisting', 'repo_name': str(Path.cwd()).lstrip('/')}
    config['env'] = environment
    config['agent']['model'] = {'name': os.environ['NULLIUS_SWE_MODEL'],
                                'api_base': os.environ['NULLIUS_SWE_BASE'],
                                'api_key': os.environ['NULLIUS_SWE_KEY']}
    config['problem_statement'] = {'type': 'text', 'text': sys.argv[2]}
    config['output_dir'] = str(Path.home() / 'swe-agent-output')
    single = RunSingle.from_config(RunSingleConfig.model_validate(config))
    single.run()
    # RunSingle returns nothing; it saves its agent's submission as a SWE-bench prediction.
    pred = single.output_dir / single.problem_statement.id / (single.problem_statement.id + '.pred')
    with answer:
        answer.write(json.loads(pred.read_text())['model_patch'] or '')


if __name__ == '__main__':
    main()
