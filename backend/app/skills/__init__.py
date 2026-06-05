"""Skill 加载器: 扫描 app/skills/*.md, parse YAML frontmatter, 暴露查询 API.

每个 skill md 必须有 YAML frontmatter:
    ---
    name: <kebab_case_id>
    description: <一句话描述, 给 agent 在 SYSTEM_PROMPT 清单里看>
    ---
    <markdown 正文 = 完整 SOP>

agent 看 SYSTEM_PROMPT 里的 (name, description) 清单 → 按症状决定加载哪个 →
调 load_skill(name) 拿到完整 markdown 正文 → 按 SOP 执行真实工具.

加载是 lazy + 模块级缓存的. 新增/修改 skill 后重启后端即生效.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

_SKILLS_DIR = Path(__file__).resolve().parent

# YAML frontmatter: 开头 --- ... --- 之间
_FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n(.*)", re.DOTALL)


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    content: str  # markdown 正文, 不含 frontmatter


def _parse_skill_file(path: Path) -> Skill | None:
    """读单个 skill md, 解析 frontmatter, 返回 Skill 或 None (出错只 warn 不 raise)."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("read %s failed: %s", path.name, exc)
        return None

    m = _FRONTMATTER_RE.match(text)
    if not m:
        logger.warning("skill %s 缺 YAML frontmatter, 跳过", path.name)
        return None

    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError as exc:
        logger.warning("skill %s frontmatter YAML 解析失败: %s", path.name, exc)
        return None

    name = (meta.get("name") or "").strip()
    description = (meta.get("description") or "").strip()
    if not name or not description:
        logger.warning("skill %s 缺 name 或 description, 跳过", path.name)
        return None

    return Skill(name=name, description=description, content=m.group(2).strip())


@lru_cache(maxsize=1)
def _all_skills() -> dict[str, Skill]:
    """启动一次性扫描所有 *.md, 缓存. 重启进程才会重新加载."""
    out: dict[str, Skill] = {}
    for p in sorted(_SKILLS_DIR.glob("*.md")):
        s = _parse_skill_file(p)
        if s is None:
            continue
        if s.name in out:
            logger.warning("skill name 冲突: %s 出现在 %s 和 %s, 后者忽略", s.name, out[s.name], p.name)
            continue
        out[s.name] = s
    logger.info("已加载 %d 个 skill: %s", len(out), sorted(out.keys()))
    return out


def list_skills_metadata() -> list[tuple[str, str]]:
    """返 [(name, description), ...], 给 SYSTEM_PROMPT 拼清单用."""
    return [(s.name, s.description) for s in _all_skills().values()]


def load_skill_content(name: str) -> str | None:
    """按 name 拿 skill markdown 正文 (不含 frontmatter). 找不到返 None."""
    s = _all_skills().get(name)
    return s.content if s else None
