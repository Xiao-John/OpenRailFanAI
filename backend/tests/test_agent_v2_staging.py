"""Import and local-action smoke check of the reduced Main Python payload."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
# Mirrors the Main-only exclusions in stageBackendPython.
EXCLUDED = {"local_inference.py", "api/local_model.py", "fuck_cr/shadow.py", "fuck_cr/parser.py"}


def include(path: Path, root: Path) -> bool:
    relative = path.relative_to(root)
    return ("__pycache__" not in relative.parts and relative.parts[0] != "pipeline"
            and (path.suffix != ".pyc" and (path.suffix != ".md" or relative.parts[0] == "prompts")) and relative.as_posix() not in EXCLUDED)


class MainPayload(unittest.TestCase):
    def test_reduced_payload_imports_and_local_action(self):
        build = (ROOT / "android/app/build.gradle.kts").read_text()
        for pattern in (*EXCLUDED, "pipeline/**"):
            self.assertIn('"' + pattern + '"', build)
        with tempfile.TemporaryDirectory(prefix="railfan-main-stage-") as directory:
            stage = Path(directory)
            source = ROOT / "backend/app"
            for path in source.rglob("*"):
                if path.is_file() and include(path, source):
                    target = stage / "app" / path.relative_to(source)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(path, target)
            program = '''
import asyncio, importlib, json, sys
sys.path.insert(0, sys.argv[1])
for name in ("app.main", "app.api.chat", "app.api.agent", "app.api.providers",
             "app.api.memory_v2", "app.api.conversation_titles", "app.api.photo_spots",
             "app.api.dictionary_updates", "app.api.software_updates", "app.api.fuck_cr",
             "app.tools.registry", "app.llm._mock", "app.agent_v2.runtime"):
    importlib.import_module(name)
from app.api.chat import chat, sessions_info
from app.models import ChatRequest
from app.agent_v2.tools import execute
from app.agent_v2.prompt import build
from app.prompts import manifest
resources = manifest()["resources"]
paths = {item["path"] for item in resources}
assert {"main/memory.md", "auxiliary/auto_memory.md", "tools/catalog.json"}.issubset(paths)
assert len(paths) == len(resources)
assert "叶芃" in build()
async def check():
    lookup = await execute("train_code_lookup", {"q": "K285"})
    assert lookup["status"] == "ok" and lookup["cards"], lookup
    result = await chat(ChatRequest(message="查询 K285", display_action={"kind":"train_schedule", "train":"AB123", "date":"2026-12-06"}))
    assert isinstance(result, dict) and "display_results" in result
    assert "agent_v2" in (await sessions_info())["supported_client_capabilities"]
asyncio.run(check())
assert not any(m == "app.pipeline" or m.startswith("app.pipeline.") for m in sys.modules)
print("Main reduced payload: imports and local parameter rejection passed")
'''
            result = subprocess.run([sys.executable, "-I", "-c", program, str(stage)],
                                    cwd=stage, env={**os.environ, "APP_VARIANT": "main", "LLM_MOCK": "true"},
                                    text=True, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
