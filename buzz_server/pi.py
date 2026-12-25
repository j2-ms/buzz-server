"""Pi prerequisite checks. Never start a session or inspect private settings."""
import json
from pathlib import Path
import stat

from . import runtime
from .errors import Error


WARNING = ("Pi can run shell commands and read or change files as the service account "
           "without asking. Extensions can add tools. Buzz Server adds no sandbox.")
PACKAGES = {
    "pi": (runtime.LOGIN["pi"][0], "@earendil-works/pi-coding-agent", "dist/bundle/cli.js", "1.10.0"),
    "pi_acp": (runtime.ADAPTERS["pi"], "pi-acp", "dist/index.js", "0.0.36"),
}


def permissions():
    # Describe the effective grant. A particular session's native tools can
    # change with settings, extensions or model choice. We don't load them.
    return {"bridge_mode": "dont-ask", "approval": "unattended", "shell": True,
            "file_access": "service_account", "extensions": "native", "active_tools": None}


def package_version(entry, package, relative, expected):
    """Bind the npm manifest to the exact system entry point."""
    return manifest_version(runtime.check_system_tool(entry), entry, package, relative, expected)


class ManifestError(Error):
    """Keep the host inventory's reason separate from untrusted package data."""
    def __init__(self, reason, entry, package, expected):
        super().__init__("prerequisite_missing", f"Cannot verify {package}@{expected} at {entry}. "
                         "Check the system npm installation and its package.json. See docs/pi.md.")
        self.reason = reason


def manifest_version(target, entry, package, relative, expected, *, uid=0):
    """Check the installed launcher or the verified target of a proposed link."""
    try:
        root = target.parents[len(Path(relative).parts) - 1]
        if root / relative != target:
            raise ValueError()
        manifest = root / "package.json"
        info = manifest.lstat()
        # Runtime or the tool-tree verifier checked every parent on the way
        # to the executable. No links, pipes or writable metadata.
        if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022:
            raise ManifestError("unsafe", entry, package, expected)
        if info.st_size > 65536:
            raise ValueError()
        doc = json.loads(manifest.read_bytes())
        if (not isinstance(doc, dict) or doc.get("name") != package or doc.get("version") != expected
                or doc.get("bin") != {Path(entry).name: relative}):
            raise ValueError()
        return expected
    except PermissionError:
        raise ManifestError("inaccessible", entry, package, expected) from None
    except (IndexError, OSError, ValueError, RecursionError):
        raise ManifestError("incompatible", entry, package, expected) from None


def installed(name):
    if name == "node":
        return ".".join(map(str, runtime.node_version()))
    return package_version(*PACKAGES[name])


def preflight():
    versions, missing = {}, []
    for name in (*PACKAGES, "node"):
        try:
            versions[name] = installed(name)
        except Error:
            if name == "node":
                missing.append("Node.js 22.19.0+ at /usr/local/bin/node or /usr/bin/node")
            else:
                entry, package, _, expected = PACKAGES[name]
                missing.append(f"{package}@{expected} at {entry}")
    if missing:
        raise Error("prerequisite_missing", "Run buzz-server prepare to check " + ", ".join(missing)
                    + ". See docs/pi.md for the administrator handoff.")
    return report(versions)


def report(versions):
    return {**versions, "managed_by": "host", "tool_permissions": permissions(), "provider_checked": False}


def render(report, *, verbose=False):
    lines = [f"Found Pi {report['pi']}, pi-acp {report['pi_acp']}, Node.js {report['node']}."]
    for check in report["checks"].values():
        if "shadows" in check:
            lines.append(f"  {check['path']} takes precedence over {check['shadows']} (not checked).")
        elif verbose:
            lines.append(f"  {check['path']}")
    if verbose:
        lines.append("Checked host entry points, npm metadata and Node version. The host administrator maintains them.")
    lines.append(WARNING if verbose else "Pi can run commands and change files as this account without asking.")
    return "\n".join(lines)
