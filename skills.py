"""skills.py — Agent Skills (SKILL.md) support for smolagents.

Implements the three-tier progressive disclosure of the Agent Skills spec
(https://agentskills.io) on top of plain smolagents primitives:

  tier 1  catalog   -> injected into the agent's `instructions` (name + description only)
  tier 2  SKILL.md  -> returned by the `load_skill` tool, on demand
  tier 3  resources -> returned by `read_skill_file`, only when the skill asks for them

Layout expected on disk:

    .agents/skills/            (or any folder you point at)
    └── pdf-processing/
        ├── SKILL.md           # YAML frontmatter (name, description) + Markdown body
        ├── scripts/extract.py
        └── references/forms.md

Requires: smolagents >= 1.26, PyYAML (already a smolagents dependency).
"""

from __future__ import annotations

import re
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import yaml

from smolagents import CodeAgent, Tool, tool

SKILL_FILE = "SKILL.md"
DEFAULT_ROOTS = (".agents/skills", "~/.agents/skills", "skills")

_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_NAME_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_MAX_DESCRIPTION_CHARS = 1024
_MAX_RESOURCE_CHARS = 30_000


def parse_skill_md(text: str) -> tuple[dict[str, Any], str]:
    """Split a SKILL.md into (frontmatter mapping, markdown body)."""
    match = _FRONTMATTER_RE.match(text)
    if match is None:
        raise ValueError("SKILL.md must start with YAML frontmatter delimited by '---'")
    try:
        meta = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid YAML frontmatter: {exc}") from exc
    if not isinstance(meta, dict):
        raise ValueError("frontmatter must be a YAML mapping")
    return meta, text[match.end():].lstrip("\n")


@dataclass
class Skill:
    name: str
    description: str
    path: Path
    instructions: str  # the SKILL.md body, without frontmatter
    resources: list[str] = field(default_factory=list)  # paths relative to the skill root
    metadata: dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:  # cheap repr in logs
        return f"{self.name} ({self.path})"


class SkillLibrary:
    """Discovers skills once, then serves their metadata, bodies and bundled files."""

    def __init__(self, roots: Sequence[str | Path] | None = None) -> None:
        self.roots = [Path(r).expanduser() for r in (roots or DEFAULT_ROOTS)]
        self.skills: dict[str, Skill] = {}
        self._discover()

    # ---------------------------------------------------------------- discovery

    def _discover(self) -> None:
        for root in self.roots:
            if not root.is_dir():
                continue
            for skill_dir in _iter_skill_dirs(root):
                try:
                    skill = _load_skill(skill_dir)
                except (ValueError, OSError) as exc:
                    warnings.warn(f"skipping {skill_dir}: {exc}", stacklevel=2)
                    continue
                if skill.name in self.skills:
                    warnings.warn(
                        f"skill {skill.name!r} found twice "
                        f"({self.skills[skill.name].path} and {skill_dir}); keeping the latter",
                        stacklevel=2,
                    )
                self.skills[skill.name] = skill

    # -------------------------------------------------------------- tier 1: catalog

    def catalog_markdown(self) -> str:
        """The block to append to the agent's `instructions`. Costs ~50-100 tokens/skill."""
        if not self.skills:
            return ""
        lines = [
            "## Skills",
            "",
            "Skills are folders of instructions and resources for specialised workflows. "
            "Only each skill's name and description are listed below.",
            "",
            "Before starting a task that matches a skill description:",
            "1. Call `load_skill(name)` and read the full instructions it returns.",
            "2. If those instructions mention bundled files, read them with `read_skill_file(name, path)`.",
            "   Do not guess a file's content.",
            "3. Use only skill names listed here.",
            "",
            "Note: Skill names are NOT Python functions. Always call `load_skill('<skill-name>')` to read the instructions, then write the Python code yourself.",
            "<available_skills>",
        ]
        for skill in self.skills.values():
            attrs = f' name="{skill.name}"'
            if skill.resources:
                attrs += f' files="{", ".join(skill.resources)}"'
            lines += [f"<skill{attrs}>", skill.description, "</skill>"]
        lines.append("</available_skills>")
        return "\n".join(lines)

    # ----------------------------------------------------- tiers 2 & 3: on demand

    def load(self, name: str) -> str:
        skill = self._get(name)
        manifest = "\n".join(f"- {path}" for path in skill.resources) or "- (no bundled files)"
        return (
            f"# Skill: {skill.name}\n\n"
            f"{skill.instructions}\n\n"
            f"## Bundled files\n{manifest}\n\n"
            f"Read any of them with read_skill_file('{skill.name}', '<path>')."
        )

    def read(self, name: str, path: str) -> str:
        skill = self._get(name)
        root = skill.path.resolve()
        target = (root / path).resolve()
        if not target.is_relative_to(root):  # no ../ escaping
            raise ValueError(f"path must stay inside the skill directory: {path!r}")
        if not target.is_file():
            raise FileNotFoundError(f"{path!r} not found. Available: {skill.resources or 'none'}")
        raw = target.read_bytes()
        if b"\x00" in raw[:1024]:
            return f"[binary file {path!r}, {len(raw)} bytes — not inlined]"
        text = raw.decode("utf-8", errors="replace")
        if len(text) > _MAX_RESOURCE_CHARS:
            text = text[:_MAX_RESOURCE_CHARS] + f"\n\n[...truncated at {_MAX_RESOURCE_CHARS} chars]"
        return text

    def _get(self, name: str) -> Skill:
        if name not in self.skills:
            raise KeyError(f"unknown skill {name!r}. Available: {sorted(self.skills)}")
        return self.skills[name]

    # ------------------------------------------------------------------- plumbing

    def tools(self) -> list[Tool]:
        """Two tools to add to any agent (CodeAgent or ToolCallingAgent)."""
        library = self

        @tool
        def load_skill(name: str) -> str:
            """Load the full instructions of an available skill.

            Args:
                name: Skill name exactly as listed in the <available_skills> catalog.
            """
            return library.load(name)

        @tool
        def read_skill_file(name: str, path: str) -> str:
            """Read a file bundled inside a skill directory (scripts/, references/, assets/, ...).

            Args:
                name: Skill name exactly as listed in the <available_skills> catalog.
                path: Path relative to the skill root, as listed in the skill's bundled files.
            """
            return library.read(name, path)

        return [load_skill, read_skill_file]

    def __len__(self) -> int:
        return len(self.skills)

    def __repr__(self) -> str:
        return f"SkillLibrary({sorted(self.skills)})"


def build_agent(
    library: SkillLibrary,
    model,
    tools: Sequence | None = None,
    instructions: str | None = None,
    agent_cls=CodeAgent,
    **agent_kwargs,
):
    """Create an agent with the skill catalog in its prompt and the skill tools attached."""
    catalog = library.catalog_markdown()
    merged = "\n\n".join(p.strip() for p in (instructions, catalog) if p and p.strip())
    return agent_cls(
        tools=[*(tools or []), *library.tools()],
        model=model,
        instructions=merged or None,
        **agent_kwargs,
    )


# ------------------------------------------------------------------ internals

def _iter_skill_dirs(root: Path):
    """Yield skill directories: subfolders containing a SKILL.md (or root itself)."""
    if (root / SKILL_FILE).is_file():
        yield root
        return
    for child in sorted(root.iterdir()):
        if child.is_dir() and (child / SKILL_FILE).is_file():
            yield child


def _load_skill(skill_dir: Path) -> Skill:
    meta, body = parse_skill_md((skill_dir / SKILL_FILE).read_text(encoding="utf-8"))

    name = meta.get("name")
    if not isinstance(name, str) or not name:
        raise ValueError("missing required frontmatter field 'name'")
    if name != skill_dir.name:
        raise ValueError(f"name {name!r} does not match directory name {skill_dir.name!r}")
    if not _NAME_RE.fullmatch(name):
        raise ValueError(f"invalid name {name!r}: lowercase letters, digits, single hyphens only")

    description = meta.get("description")
    if not isinstance(description, str) or not description.strip():
        raise ValueError("missing required frontmatter field 'description'")
    description = " ".join(description.split())[:_MAX_DESCRIPTION_CHARS]

    resources = sorted(
        p.relative_to(skill_dir).as_posix()
        for p in skill_dir.rglob("*")
        if p.is_file() and p.name != SKILL_FILE
    )
    return Skill(
        name=name,
        description=description,
        path=skill_dir,
        instructions=body.strip(),
        resources=resources,
        metadata=meta,
    )


if __name__ == "__main__":
    from smolagents import InferenceClientModel, WebSearchTool

    library = SkillLibrary()  # scans ./.agents/skills, ~/.agents/skills, ./skills
    print(library)            # e.g. SkillLibrary(['pdf-processing', 'dataset-publishing'])
    print(library.catalog_markdown()[:400])

    agent = build_agent(
        library,
        model=InferenceClientModel(),
        tools=[WebSearchTool()],
        instructions="You are a careful assistant. Cite the skill you used.",
        max_steps=15,
    )
    print(agent.run("Fill out the PDF form in ./inbox/w9.pdf and save a filled copy."))