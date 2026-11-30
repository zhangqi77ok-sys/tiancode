"""Skill discovery, frontmatter parsing, and prompt formatting."""

import os
from pathlib import Path
from typing import Any, Dict, List, Optional
import yaml

from tiancode.skills.models import Skill


def _path_keeping_final_component(raw: Path) -> Path:
    """Absolute path that does not resolve the last component."""
    raw = raw.expanduser()
    if not raw.is_absolute():
        raw = Path.cwd() / raw
    try:
        parent = raw.parent.resolve()
    except OSError:
        parent = raw.parent.absolute()
    return parent / raw.name


class SkillLoader:
    """Discovers, parses, and formats pluggable skills from workspace and global directories."""

    def __init__(
        self,
        workspace_dir: Optional[Path] = None,
        global_skills_dir: Optional[Path] = None,
    ) -> None:
        self.workspace_dir = (workspace_dir or Path(".")).resolve()
        self.global_skills_dir = _path_keeping_final_component(
            global_skills_dir or (Path.home() / ".tiancode" / "skills")
        )

    def parse_skill_file(self, skill_file: Path, is_global: bool = False) -> Optional[Skill]:
        """Parse a SKILL.md file. A symlink or hard link is not opened."""
        from tiancode.core.path_safety import is_shared_hardlink

        if skill_file.is_symlink() or is_shared_hardlink(skill_file) or not skill_file.is_file():
            return None

        try:
            content = skill_file.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return None

        fallback_name = skill_file.parent.name
        fallback_desc = f"Domain skill for {fallback_name}"

        name = fallback_name
        description = fallback_desc

        if content.startswith("---"):
            parts = content.split("---", 2)
            if len(parts) >= 3:
                yaml_block = parts[1].strip()
                try:
                    meta = yaml.safe_load(yaml_block)
                    if isinstance(meta, dict):
                        name = str(meta.get("name", fallback_name)).strip()
                        description = str(meta.get("description", fallback_desc)).strip()
                except Exception:
                    pass

        return Skill(
            name=name,
            description=description,
            file_path=skill_file,
            is_global=is_global,
            raw_content=content,
        )

    def _scan_directory(
        self,
        base_dir: Path,
        is_global: bool,
        *,
        contain_root: Optional[Path] = None,
    ) -> List[Skill]:
        """Scan one skills directory. Do not follow a symlink or leave contain_root."""
        if base_dir.is_symlink():
            return []
        if contain_root is not None:
            try:
                if not base_dir.resolve().is_relative_to(contain_root):
                    return []
            except OSError:
                return []
        if not base_dir.exists() or not base_dir.is_dir():
            return []

        skills: List[Skill] = []
        for child in base_dir.iterdir():
            if child.is_symlink() or not child.is_dir():
                continue
            skill_path = child / "SKILL.md"
            if skill_path.is_symlink() or not skill_path.is_file():
                continue
            skill = self.parse_skill_file(skill_path, is_global=is_global)
            if skill:
                skills.append(skill)
        return skills

    def load_all_skills(self) -> List[Skill]:
        """Load all skills with workspace-level skills overriding global ones."""
        skills_map: Dict[str, Skill] = {}

        # 1. Global skills
        for s in self._scan_directory(self.global_skills_dir, is_global=True):
            skills_map[s.name] = s

        # 2. Workspace skills (.tiancode/skills)
        ws_skills_dir = self.workspace_dir / ".tiancode" / "skills"
        for s in self._scan_directory(ws_skills_dir, is_global=False, contain_root=self.workspace_dir):
            skills_map[s.name] = s

        return sorted(skills_map.values(), key=lambda x: x.name)

    def format_prompt_catalog(self) -> str:
        """Render a concise markdown index of available skills for prompt injection."""
        skills = self.load_all_skills()
        if not skills:
            return ""

        lines = [
            "\n【可用扩展技能 (Skills)】",
            "以下为当前已安装的专家技能。当任务涉及对应领域时，请主动调用 read_skill 工具查阅对应技能规范（项目技能与全局技能均可直接读取）：",
        ]
        for s in skills:
            rel_or_abs = (
                os.path.relpath(s.file_path, self.workspace_dir)
                if not s.is_global
                else str(s.file_path)
            )
            lines.append(f"- **{s.name}** (`{rel_or_abs}`): {s.description}")

        return "\n".join(lines)

    def read_skill(self, skill_name: str) -> str:
        """Read full markdown body of a validated workspace or global skill by name."""
        target = (skill_name or "").strip().strip("`\"' ").lower()
        skills = self.load_all_skills()
        if not target:
            available = ", ".join(s.name for s in skills) or "无"
            return f"请提供技能名称 (skill_name)。当前可用技能: {available}"

        matched = next((s for s in skills if s.name.lower() == target), None)
        if matched is None:
            available = ", ".join(s.name for s in skills) or "无"
            return f"未找到名为 '{skill_name}' 的技能。当前可用技能: {available}"

        scope = "全局技能" if matched.is_global else "项目技能"
        body = matched.get_body() or matched.raw_content.strip()
        return f"# Skill: {matched.name} ({scope})\n来源路径: {matched.file_path}\n\n{body}"


def create_skill_tools(skill_loader: SkillLoader) -> List[Any]:
    """Create read-only whitelist tools for inspecting validated workspace and global skills."""
    from langchain_core.tools import tool

    @tool
    def read_skill(skill_name: str) -> str:
        """读取已验证的项目技能或全局技能 (~/.tiancode/skills) 完整规范文档。

        Args:
            skill_name: 技能名称（与【可用扩展技能 (Skills)】列表中的名称一致）。
        """
        return skill_loader.read_skill(skill_name)

    return [read_skill]
