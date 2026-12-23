"""Turn audits into something to read, paste or parse."""

import json
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from .checks import SEVERITIES, Finding, plural

SHOWN = 6  # evidence lines per finding, except in JSON


@dataclass
class Audit:
    name: str
    findings: List[Finding] = field(default_factory=list)
    meta: Optional[Dict[str, Any]] = None
    error: Optional[str] = None

    def count(self, severity: str) -> int:
        return sum(finding.severity == severity for finding in self.findings)


def worst_first(audits: List[Audit]) -> List[Audit]:
    return sorted(audits, key=lambda a: ([-a.count(s) for s in SEVERITIES], a.name.lower()))


def _evidence(finding: Finding) -> List[str]:
    extra = len(finding.evidence) - SHOWN
    return finding.evidence[:SHOWN] + ([f"… and {extra:,} more"] if extra > 0 else [])


def _summary(audits: List[Audit]) -> str:
    counts = ", ".join(f"{sum(a.count(s) for a in audits)} {s}" for s in SEVERITIES)
    return f"{plural(len(audits), 'repo')} checked: {counts}"


def text(audits: List[Audit]) -> str:
    lines: List[str] = []
    for audit in worst_first(audits):
        stars = f"  ({plural(audit.meta['stargazers_count'], 'star')})" if audit.meta else ""
        lines += [f"{audit.name}{stars}", "-" * len(audit.name)]
        if audit.error:
            lines.append(f"  could not be checked: {audit.error}")
        elif not audit.findings:
            lines.append("  nothing to report")
        for finding in audit.findings:
            lines.append(f"  {finding.severity.upper():<7} {finding.title}  [{finding.check}]")
            lines += [f"            {item}" for item in _evidence(finding)]
            lines.append(f"          > {finding.fix}")
        lines.append("")
    return "\n".join(lines + [_summary(audits)])


def markdown(audits: List[Audit]) -> str:
    lines = ["# Repository audit", "", _summary(audits), "",
             "| Repository | High | Medium | Low |", "|---|--:|--:|--:|"]
    ordered = worst_first(audits)
    for audit in ordered:
        cells = ["not checked", "", ""] if audit.error else [str(audit.count(s)) for s in SEVERITIES]
        lines.append(f"| {audit.name} | {' | '.join(cells)} |")
    for audit in ordered:
        if not audit.findings and not audit.error:
            continue
        lines += ["", f"## {audit.name}", ""]
        if audit.error:
            lines.append(f"Could not be checked: {audit.error}")
        for finding in audit.findings:
            lines.append(f"- [ ] **{finding.severity}** · {finding.title}. {finding.fix}")
            lines += [f"  - `{item.replace('`', '')}`" for item in _evidence(finding)]
    return "\n".join(lines) + "\n"


def as_json(audits: List[Audit]) -> str:
    return json.dumps([
        {"name": audit.name, "error": audit.error, "findings": [asdict(f) for f in audit.findings]}
        for audit in worst_first(audits)
    ], indent=2)


FORMATS = {"text": text, "markdown": markdown, "json": as_json}
