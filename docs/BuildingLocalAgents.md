# Building a Local Agentic AI with Qwen3, Transformers, and smolagents (with MCP)

This post walks through building an agent that runs **entirely on your own hardware**:

- **Reasoning model:** [`Qwen/Qwen3-4B-Instruct-2507`](https://huggingface.co) loaded through Hugging Face `transformers`
- **Agent framework:** [`smolagents`](https://huggingface.co) — a lightweight Python agent library
- **Tools:** Any [Model Context Protocol (MCP)](https://modelcontextprotocol.io) server

No API keys. No vendor lock-in. Because tools come from MCP, the agent's capabilities are swappable without touching your orchestration code.

---

## Why This Stack

| Piece | Role | Why It Fits |
| :--- | :--- | :--- |
| `Qwen3-4B-Instruct-2507` | Reasoning engine | 4B parameters, strong instruction following and tool use, ~256k context, ~9 GB VRAM in `bfloat16` |
| `transformers` | Model loading | `smolagents.TransformersModel` wraps local checkpoints directly |
| `smolagents` | Agent loop, memory, tool dispatch | Minimal abstractions with a built-in MCP client |
| MCP | Tool interface | One open protocol with thousands of existing tool servers |

**Core principle:** The agent and its tools are decoupled. You write the agent loop once and point it at different MCP servers as your needs change.

---

## Installation

Create a virtual environment and install `smolagents` with both the `transformers` and `mcp` extras:

```bash
python -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

pip install "smolagents[transformers,mcp]"
```

Optional extras for built-in utilities and a Gradio debug UI:

```bash
pip install "smolagents[toolkit,gradio]"
```

**Note:** The `mcp` extra installs the official Python `mcp` SDK (`StdioServerParameters`). If you plan to spawn local MCP servers via `uvx`, also install [`uv`](https://astral.sh).

Verify your environment:

```python
import mcp
import smolagents
import transformers

print(smolagents.__version__, transformers.__version__)
```

---

## Step 1 — Load Qwen3 as the Agent Brain

`smolagents` provides `TransformersModel` to load a local checkpoint and adapt it to the agent interface:

```python
from smolagents import TransformersModel

model = TransformersModel(
    model_id="Qwen/Qwen3-4B-Instruct-2507",
    torch_dtype="bfloat16",
    device_map="auto",
    max_new_tokens=2048,
)
```

Key configuration details:

- `torch_dtype` takes a string (`"bfloat16"`, `"float16"`, or `"float32"`). Use `"float16"` if your GPU lacks native `bfloat16` support.
- `device_map="auto"` shards weights across available GPUs (or falls back to CPU).
- `Qwen3-4B-Instruct-2507` is a non-thinking instruct checkpoint, so `enable_thinking=False` is unnecessary. If you swap in a hybrid Qwen3 reasoning checkpoint, pass `apply_chat_template_kwargs={"enable_thinking": False}`.
- `max_new_tokens` defaults to `4096`; lowering it to `1024` or `2048` keeps individual agent steps responsive.

Run a quick sanity check:

```python
response = model([{"role": "user", "content": [{"type": "text", "text": "Say OK."}]}])
print(response)
```

---

## Step 2 — Choose Your Agent Type

`smolagents` offers two primary agent classes. Choosing the right one is critical for a 4B parameter model.

### `ToolCallingAgent` (Recommended for 4B Models)

The model emits structured JSON tool calls parsed via the tokenizer's chat template. It is predictable for smaller models, though multi-step loops require additional LLM turns:

```python
from smolagents import ToolCallingAgent

agent = ToolCallingAgent(model=model, tools=tools, max_steps=8)
```

### `CodeAgent` (Best for Larger Models)

The model writes executable Python snippets to call tools, filter results, and loop in a single step:

```python
from smolagents import CodeAgent

agent = CodeAgent(model=model, tools=tools, max_steps=8)
```

**Recommendation:** Start with `ToolCallingAgent` when running a 4B model, then benchmark `CodeAgent` on your specific tasks before switching.

---

## Step 3 — Attach an MCP Server

`ToolCollection.from_mcp()` connects to an MCP server and exposes its tools as native `smolagents` `Tool` objects.

### Option A — Local Stdio Server (Subprocess)

Spawn a local MCP server as a child process:

```python
import os
from mcp import StdioServerParameters
from smolagents import ToolCallingAgent, ToolCollection, TransformersModel

model = TransformersModel(
    model_id="Qwen/Qwen3-4B-Instruct-2507",
    torch_dtype="bfloat16",
    device_map="auto",
)

server = StdioServerParameters(
    command="uvx",
    args=["--quiet", "mcp-server-fetch"],
    env={"UV_PYTHON": "3.12", **os.environ},
)

with ToolCollection.from_mcp(server, trust_remote_code=True) as tool_collection:
    agent = ToolCallingAgent(
        model=model,
        tools=[*tool_collection.tools],
        max_steps=8,
    )
    print(agent.run("Fetch https://huggingface.co and summarize the tool docs."))
```

Important rules for MCP sessions:

- **Keep the agent inside the `with` block:** `ToolCollection.from_mcp()` is a context manager. Exiting the block closes the MCP session, causing subsequent tool calls to fail.
- **`trust_remote_code=True` is mandatory:** Connecting to an MCP server executes external tool code on your system, so `smolagents` requires explicit opt-in.

### Option B — Remote HTTP Server

Connect to an existing network MCP endpoint using `streamable-http` (or legacy `sse`):

```python
with ToolCollection.from_mcp(
    {"url": "http://127.0.0", "transport": "streamable-http"},
    trust_remote_code=True,
) as tool_collection:
    agent = ToolCallingAgent(model=model, tools=[*tool_collection.tools], max_steps=8)
    print(agent.run("List available resources."))
```

### Option C — Multiple MCP Servers Simultaneously

Use `MCPClient` to manage a list of servers without nesting context managers:

```python
import os
from mcp import StdioServerParameters
from smolagents import MCPClient, ToolCallingAgent

servers = [
    StdioServerParameters(
        command="uvx",
        args=["--quiet", "mcp-server-fetch"],
        env={"UV_PYTHON": "3.12", **os.environ},
    ),
    {"url": "http://127.0.0", "transport": "streamable-http"},
]

with MCPClient(servers, adapter_kwargs={"trust_remote_code": True}) as mcp_tools:
    agent = ToolCallingAgent(model=model, tools=[*mcp_tools], max_steps=10)
    print(agent.run("Fetch the latest docs and summarize them."))
```

**Warning:** Tool names must be unique across connected servers. If two servers expose a tool with the exact same name (such as `search`), tool routing becomes ambiguous.

---

## Step 4 — Mix MCP Tools with Custom Python Tools

Decorate any typed Python function with `@tool` and pass it alongside your MCP tools:

```python
import json
from pathlib import Path
from smolagents import ToolCallingAgent, ToolCollection, tool

WORKSPACE = Path.cwd().resolve()


def workspace_path(name: str) -> Path:
    """Resolve a workspace-relative path, rejecting escapes and symlinks out of PWD."""
    relative = Path(name)
    if relative.is_absolute():
        raise ValueError("Use a workspace-relative path")
    path = (WORKSPACE / relative).resolve()
    if not path.is_relative_to(WORKSPACE):
        raise ValueError("Path escapes workspace")
    return path


@tool
def load_config(path: str) -> dict:
    """Load a JSON config from within the current workspace.

    Args:
        path: Workspace-relative path to the JSON file.
    """
    with workspace_path(path).open("r", encoding="utf-8") as f:
        return json.load(f)


with ToolCollection.from_mcp(server, trust_remote_code=True) as tc:
    agent = ToolCallingAgent(
        model=model,
        tools=[*tc.tools, load_config],
        max_steps=8,
    )
```

Type annotations and Google-style `Args:` docstrings are parsed directly into the model's tool schema—clear descriptions dramatically improve tool selection accuracy on 4B models.

---

## Step 5 — Build a Custom MCP Server

Create a reusable MCP server with `FastMCP` so the same tools work across Claude Desktop, Cursor, and `smolagents`:

```python
# weather_server.py
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("weather")


@mcp.tool()
def get_temperature(city: str) -> str:
    """Return the current temperature in a given city."""
    fake_db = {"Oslo": "13°C", "Tokyo": "27°C", "Lima": "19°C"}
    return f"{city}: {fake_db.get(city, 'unknown')}"


if __name__ == "__main__":
    mcp.run(transport="stdio")
```

Wire it into `smolagents` via `StdioServerParameters`:

```python
import os
from mcp import StdioServerParameters

server = StdioServerParameters(
    command="uv",
    args=["run", "weather_server.py"],
    env={"UV_PYTHON": "3.12", **os.environ},
)
```

Test the server standalone with the MCP Inspector before connecting your agent:

```bash
npx @modelcontextprotocol/inspector uv run weather_server.py
```

---

## Step 6 — Tuning a 4B Model for Reliable Execution

### Add Explicit Stopping Rules via `instructions`

Pass custom behavioral constraints directly through `instructions` (which `smolagents` injects cleanly into the system prompt template):

```python
agent = ToolCallingAgent(
    model=model,
    tools=[*tool_collection.tools],
    max_steps=8,
    verbosity_level=2,
    planning_interval=3,
    instructions=(
        "Before calling any tool, state in one short sentence which tool you are calling and why. "
        "Never call the same tool twice with identical arguments. "
        "When you have enough information, answer immediately and stop calling tools."
    ),
)
```

### Troubleshooting Table

| Symptom | Fix |
| :--- | :--- |
| Agent loops on the same tool | Lower `max_steps` and add a "never repeat identical tool calls" rule in `instructions` |
| Tool output overflows context | Truncate long strings inside the tool function (e.g., cap at 2,000–4,000 chars) |
| Model ignores a valid tool | Rewrite the function docstring and `Args:` description to be explicit |
| Out of VRAM | Lower `max_new_tokens` or load in 4-bit via `BitsAndBytesConfig` |
| Slow CPU/GPU generation | Offload inference to a local vLLM server and use `smolagents.VLLMModel` |

### 4-Bit Quantization for 6–8 GB GPUs

Full `bfloat16` weights require ~9 GB VRAM. On smaller GPUs, pass a `BitsAndBytesConfig` object inside `model_kwargs`:

```python
from smolagents import TransformersModel
from transformers import BitsAndBytesConfig

bnb_config = BitsAndBytesConfig(load_in_4bit=True)

model = TransformersModel(
    model_id="Qwen/Qwen3-4B-Instruct-2507",
    torch_dtype="bfloat16",
    device_map="auto",
    model_kwargs={"quantization_config": bnb_config},
)
```

---

## Workspace instructions with `AGENTS.md`

Create an `AGENTS.md` in the directory from which you launch `agent.py`. The example below loads it explicitly into `instructions`; smolagents does not need automatic file discovery for this approach.

```markdown
# Agent Rules

- PWD is the project workspace root. Keep all project files, temporary files, and outputs inside PWD.
- Use workspace-relative paths. Do not write outside PWD or follow symlinks that escape it.
- You may create reusable helper applications. Check existing helpers before creating duplicates.
- Python helpers must use argparse and provide --help with at least one working example.
- Document helper inputs, outputs, dependencies, errors, and invocation examples.
- Test helpers, including --help and an invalid-input case, before sharing.
- Publish a reusable helper with a SKILL.md explaining when and how to use it.
```

This is an instruction to the model, **not a filesystem sandbox**. The `load_config` and `save_note` examples independently check their file paths. Any MCP code execution or package installation also needs separate restrictions if the agent will be allowed to modify files.

---

## Complete Working Example

```python
"""Local agentic AI: Qwen3-4B-Instruct-2507 + smolagents + MCP."""

import os
from pathlib import Path
from mcp import StdioServerParameters
from smolagents import ToolCallingAgent, ToolCollection, TransformersModel, tool

MODEL_ID = "Qwen/Qwen3-4B-Instruct-2507"
WORKSPACE = Path.cwd().resolve()


def workspace_path(name: str) -> Path:
    relative = Path(name)
    if relative.is_absolute():
        raise ValueError("Use a workspace-relative path")
    path = (WORKSPACE / relative).resolve()
    if not path.is_relative_to(WORKSPACE):
        raise ValueError("Path escapes workspace")
    return path


@tool
def save_note(text: str) -> str:
    """Append a note to notes.txt and confirm.

    Args:
        text: The note content to save.
    """
    with workspace_path("notes.txt").open("a", encoding="utf-8") as f:
        f.write(text.rstrip() + "\n")
    return "saved"


def main():
    model = TransformersModel(
        model_id=MODEL_ID,
        torch_dtype="bfloat16",
        device_map="auto",
        max_new_tokens=1024,
    )

    server = StdioServerParameters(
        command="uvx",
        args=["--quiet", "mcp-server-fetch"],
        env={"UV_PYTHON": "3.12", **os.environ},
    )

    # Keep agent execution inside the MCP context manager
    with ToolCollection.from_mcp(server, trust_remote_code=True) as tc:
        agent = ToolCallingAgent(
            model=model,
            tools=[*tc.tools, save_note],
            max_steps=6,
            verbosity_level=2,
            instructions=(
                workspace_path("AGENTS.md").read_text(encoding="utf-8")
                + "\nBefore each tool call, say what you are doing. "
                + "Stop calling tools as soon as you can answer."
            ),
        )

        answer = agent.run(
            "Fetch https://huggingface.co, "
            "list its three main features, then save them with save_note."
        )
        print("\n=== ANSWER ===")
        print(answer)


if __name__ == "__main__":
    main()
```

Save `AGENTS.md` next to `agent.py`, then run the script from that directory:

```bash
python agent.py
```

Expected execution trace:

```text
Executing tool: fetch
args: {"url": "https://huggingface.co"}
Observation: ...
Executing tool: save_note
args: {"text": "1. Minimal abstractions ..."}
Observation: saved
=== ANSWER ===
...
```

---

## Debugging Checklist

- **Enable verbose logs:** Set `verbosity_level=2` during development to inspect every step, tool payload, and observation.
- **Test MCP servers standalone:** Run `npx @modelcontextprotocol/inspector` first to verify the server starts cleanly before debugging the agent.
- **Inspect registered tools:** Print `[t.name for t in tc.tools]` inside the `with` block to confirm exact tool names exposed to the model.
- **Verify the chat template:** Confirm your tokenizer includes tool-calling markers with `print(model.tokenizer.chat_template[:500])`.
- **Isolate the base model:** Call `model(messages)` directly if tool formatting breaks to verify basic generation works.

---

## Practical Limitations

- **4B reasoning ceiling:** Complex multi-hop tasks with ambiguous schemas can still trip up a 4B model; keep tool definitions narrow and explicit.
- **Code execution safety:** `CodeAgent`'s local Python interpreter is not a full security boundary—use `DockerExecutor` or `E2BExecutor` when running untrusted code.
- **MCP server trust:** Local `stdio` MCP servers run with your user permissions on disk and network; audit third-party servers before enabling `trust_remote_code=True`.
- **API churn:** `smolagents` evolves rapidly across minor releases; pin exact versions in `requirements.txt` or `pyproject.toml`.

---

## Summary

Combining `Qwen3-4B-Instruct-2507`, `transformers`, `smolagents`, and MCP gives you a self-contained local agent in ~50 lines of Python—with standardized, swappable tools and zero cloud dependencies.
