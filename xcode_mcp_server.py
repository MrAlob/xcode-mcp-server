#!/usr/bin/env python3
"""
Xcode MCP Server — provides Xcode project management tools via MCP protocol.

Wraps xcodebuild, xcrun, and file operations to expose Xcode project capabilities
as MCP tools. Compatible with macOS 15.x where Apple's mcpbridge is broken.

Usage: python3 xcode_mcp_server.py
"""

import json
import subprocess
import sys
import os
import glob
import re
from pathlib import Path
from typing import Any

# ── MCP Protocol ────────────────────────────────────────────────────────────

def send_message(msg: dict):
    """Send a JSON-RPC message to stdout."""
    data = json.dumps(msg)
    sys.stdout.write(data + "\n")
    sys.stdout.flush()

def read_message() -> dict | None:
    """Read a JSON-RPC message from stdin."""
    line = sys.stdin.readline()
    if not line:
        return None
    return json.loads(line.strip())

# ── Tool Definitions ────────────────────────────────────────────────────────

TOOLS = [
    {
        "name": "xcode_status",
        "description": "Get Xcode version, SDK paths, and available simulators.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "xcode_list_projects",
        "description": "List all .xcodeproj and .xcworkspace files under a directory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Directory to search (default: current directory)"},
            },
        },
    },
    {
        "name": "xcode_list_schemes",
        "description": "List all schemes in an Xcode project or workspace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Path to .xcodeproj or .xcworkspace"},
            },
            "required": ["project"],
        },
    },
    {
        "name": "xcode_list_targets",
        "description": "List all targets in an Xcode project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Path to .xcodeproj"},
            },
            "required": ["project"],
        },
    },
    {
        "name": "xcode_build",
        "description": "Build an Xcode project. Returns build output and success/failure.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Path to .xcodeproj or .xcworkspace"},
                "scheme": {"type": "string", "description": "Scheme to build (auto-detected if not provided)"},
                "configuration": {"type": "string", "description": "Build configuration (Debug/Release, default: Debug)"},
                "destination": {"type": "string", "description": "Build destination (e.g., 'platform=iOS Simulator,name=iPhone 16')"},
                "sdk": {"type": "string", "description": "SDK to build against (e.g., 'iphonesimulator', 'iphoneos')"},
            },
        },
    },
    {
        "name": "xcode_test",
        "description": "Run tests for an Xcode project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Path to .xcodeproj or .xcworkspace"},
                "scheme": {"type": "string", "description": "Scheme to test (auto-detected if not provided)"},
                "configuration": {"type": "string", "description": "Build configuration (default: Debug)"},
                "destination": {"type": "string", "description": "Test destination"},
                "only_testing": {"type": "string", "description": "Specific test target to run (e.g., 'MyAppTests')"},
            },
        },
    },
    {
        "name": "xcode_clean",
        "description": "Clean an Xcode project build folder.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Path to .xcodeproj or .xcworkspace"},
                "scheme": {"type": "string", "description": "Scheme to clean (auto-detected if not provided)"},
            },
        },
    },
    {
        "name": "xcode_run",
        "description": "Build and run an Xcode project in the simulator.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Path to .xcodeproj or .xcworkspace"},
                "scheme": {"type": "string", "description": "Scheme to run (auto-detected if not provided)"},
                "configuration": {"type": "string", "description": "Build configuration (default: Debug)"},
                "device": {"type": "string", "description": "Simulator device name (default: iPhone 16)"},
            },
        },
    },
    {
        "name": "xcode_list_simulators",
        "description": "List available iOS simulators.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "runtime": {"type": "string", "description": "Filter by runtime (e.g., 'iOS 18.4')"},
            },
        },
    },
    {
        "name": "xcode_boot_simulator",
        "description": "Boot a simulator by name or UDID.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Simulator device name or UDID"},
            },
            "required": ["device"],
        },
    },
    {
        "name": "xcode_read_file",
        "description": "Read a source file from the filesystem.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute or relative path to the file"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "xcode_write_file",
        "description": "Write content to a source file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute or relative path to the file"},
                "content": {"type": "string", "description": "File content to write"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "xcode_grep",
        "description": "Search for a regex pattern across files in a directory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Regex pattern to search for"},
                "path": {"type": "string", "description": "Directory to search (default: current directory)"},
                "file_glob": {"type": "string", "description": "File glob filter (e.g., '*.swift', '*.m')"},
                "max_results": {"type": "integer", "description": "Max results (default: 50)"},
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "xcode_list_files",
        "description": "List files in a directory, optionally filtered by glob pattern.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Directory path (default: current directory)"},
                "pattern": {"type": "string", "description": "Glob pattern (e.g., '*.swift')"},
                "recursive": {"type": "boolean", "description": "Search recursively (default: false)"},
            },
        },
    },
    {
        "name": "xcode_project_info",
        "description": "Get detailed info about an Xcode project from project.pbxproj.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Path to .xcodeproj"},
            },
            "required": ["project"],
        },
    },
]

# ── Helpers ─────────────────────────────────────────────────────────────────

XCODEBUILD = "xcodebuild"
XCRUN = "xcrun"

def run_cmd(cmd: list[str], timeout: int = 120) -> dict:
    """Run a command and return stdout/stderr/exit_code."""
    xcode_bin = "/Applications/Xcode.app/Contents/Developer/usr/bin"
    base_path = os.environ.get("PATH", "")
    xcode_path = f"{xcode_bin}:{base_path}" if xcode_bin not in base_path else base_path
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, "DEVELOPER_DIR": "/Applications/Xcode.app/Contents/Developer", "PATH": xcode_path},
        )
        return {
            "success": result.returncode == 0,
            "exit_code": result.returncode,
            "stdout": result.stdout.strip(),
            "stderr": result.stderr.strip(),
        }
    except subprocess.TimeoutExpired:
        return {"success": False, "exit_code": -1, "stdout": "", "stderr": f"Command timed out after {timeout}s"}
    except Exception as e:
        return {"success": False, "exit_code": -1, "stdout": "", "stderr": str(e)}

def text_result(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}]}

def error_result(msg: str) -> dict:
    return {"content": [{"type": "text", "text": f"ERROR: {msg}"}], "isError": True}

def find_project(path: str | None = None) -> str | None:
    """Auto-detect .xcodeproj or .xcworkspace in a directory."""
    search_dir = path or os.getcwd()
    for ext in [".xcworkspace", ".xcodeproj"]:
        matches = glob.glob(os.path.join(search_dir, f"*{ext}"))
        if matches:
            return matches[0]
    return None

def auto_detect_scheme(project: str) -> str | None:
    """Auto-detect the first scheme in a project."""
    result = run_cmd([XCODEBUILD, "-list", "-project" if project.endswith(".xcodeproj") else "-workspace", project], timeout=15)
    if result["success"]:
        # Parse schemes from output
        lines = result["stdout"].split("\n")
        for line in lines:
            line = line.strip()
            if line and not line.startswith("Information about") and not line.startswith("Schemes:"):
                return line
    return None

# ── Tool Handlers ───────────────────────────────────────────────────────────

def handle_xcode_status(args: dict) -> dict:
    ver = run_cmd([XCODEBUILD, "-version"], timeout=10)
    sdk = run_cmd([XCODEBUILD, "-showsdks"], timeout=10)
    return text_result(f"Xcode:\n{ver['stdout']}\n\nSDKs:\n{sdk['stdout']}")

def handle_xcode_list_projects(args: dict) -> dict:
    path = args.get("path", os.getcwd())
    projects = []
    for ext in [".xcodeproj", ".xcworkspace"]:
        projects.extend(glob.glob(os.path.join(path, "**", f"*{ext}"), recursive=True))
    if not projects:
        return text_result(f"No Xcode projects found under {path}")
    return text_result("\n".join(sorted(projects)))

def handle_xcode_list_schemes(args: dict) -> dict:
    project = args["project"]
    if not os.path.exists(project):
        return error_result(f"Project not found: {project}")
    flag = "-workspace" if project.endswith(".xcworkspace") else "-project"
    result = run_cmd([XCODEBUILD, "-list", flag, project], timeout=15)
    if not result["success"]:
        return error_result(result["stderr"])
    return text_result(result["stdout"])

def handle_xcode_list_targets(args: dict) -> dict:
    project = args["project"]
    if not os.path.exists(project):
        return error_result(f"Project not found: {project}")
    result = run_cmd([XCODEBUILD, "-list", "-project", project], timeout=15)
    if not result["success"]:
        return error_result(result["stderr"])
    # Parse targets section
    lines = result["stdout"].split("\n")
    targets = []
    in_targets = False
    for line in lines:
        if "Targets:" in line:
            in_targets = True
            continue
        if in_targets:
            stripped = line.strip()
            if stripped and not stripped.startswith("Build Configurations") and not stripped.startswith("Schemes"):
                targets.append(stripped)
            elif stripped.startswith("Build Configurations") or stripped.startswith("Schemes"):
                break
    return text_result("\n".join(targets) if targets else "No targets found")

def handle_xcode_build(args: dict) -> dict:
    project = args.get("project") or find_project()
    if not project:
        return error_result("No project specified and none auto-detected")
    
    scheme = args.get("scheme") or auto_detect_scheme(project)
    if not scheme:
        return error_result("No scheme specified and none auto-detected")
    
    cmd = [XCODEBUILD]
    if project.endswith(".xcworkspace"):
        cmd += ["-workspace", project]
    else:
        cmd += ["-project", project]
    cmd += ["-scheme", scheme]
    
    if args.get("configuration"):
        cmd += ["-configuration", args["configuration"]]
    if args.get("destination"):
        cmd += ["-destination", args["destination"]]
    if args.get("sdk"):
        cmd += ["-sdk", args["sdk"]]
    else:
        cmd += ["-sdk", "iphonesimulator"]
    
    cmd.append("build")
    
    result = run_cmd(cmd, timeout=300)
    output = f"BUILD {'SUCCEEDED' if result['success'] else 'FAILED'} (exit {result['exit_code']})\n\n"
    if result["stdout"]:
        output += result["stdout"][-4000:]  # Last 4000 chars
    if result["stderr"]:
        output += f"\n--- STDERR ---\n{result['stderr'][-2000:]}"
    return text_result(output)

def handle_xcode_test(args: dict) -> dict:
    project = args.get("project") or find_project()
    if not project:
        return error_result("No project specified and none auto-detected")
    
    scheme = args.get("scheme") or auto_detect_scheme(project)
    if not scheme:
        return error_result("No scheme specified and none auto-detected")
    
    cmd = [XCODEBUILD]
    if project.endswith(".xcworkspace"):
        cmd += ["-workspace", project]
    else:
        cmd += ["-project", project]
    cmd += ["-scheme", scheme]
    
    if args.get("configuration"):
        cmd += ["-configuration", args["configuration"]]
    if args.get("destination"):
        cmd += ["-destination", args["destination"]]
    else:
        cmd += ["-destination", "platform=iOS Simulator,name=iPhone 16"]
    if args.get("only_testing"):
        cmd += ["-only-testing", args["only_testing"]]
    
    cmd.append("test")
    
    result = run_cmd(cmd, timeout=300)
    output = f"TESTS {'PASSED' if result['success'] else 'FAILED'} (exit {result['exit_code']})\n\n"
    if result["stdout"]:
        output += result["stdout"][-4000:]
    if result["stderr"]:
        output += f"\n--- STDERR ---\n{result['stderr'][-2000:]}"
    return text_result(output)

def handle_xcode_clean(args: dict) -> dict:
    project = args.get("project") or find_project()
    if not project:
        return error_result("No project specified and none auto-detected")
    
    scheme = args.get("scheme") or auto_detect_scheme(project)
    
    cmd = [XCODEBUILD]
    if project.endswith(".xcworkspace"):
        cmd += ["-workspace", project]
    else:
        cmd += ["-project", project]
    if scheme:
        cmd += ["-scheme", scheme]
    cmd.append("clean")
    
    result = run_cmd(cmd, timeout=120)
    return text_result(f"CLEAN {'SUCCEEDED' if result['success'] else 'FAILED'}\n\n{result['stdout']}\n{result['stderr']}")

def handle_xcode_run(args: dict) -> dict:
    project = args.get("project") or find_project()
    if not project:
        return error_result("No project specified and none auto-detected")
    
    scheme = args.get("scheme") or auto_detect_scheme(project)
    if not scheme:
        return error_result("No scheme specified and none auto-detected")
    
    device = args.get("device", "iPhone 16")
    config = args.get("configuration", "Debug")
    
    # Build first
    build_cmd = [XCODEBUILD]
    if project.endswith(".xcworkspace"):
        build_cmd += ["-workspace", project]
    else:
        build_cmd += ["-project", project]
    build_cmd += ["-scheme", scheme, "-configuration", config, "-sdk", "iphonesimulator", "build"]
    
    build_result = run_cmd(build_cmd, timeout=300)
    if not build_result["success"]:
        return text_result(f"BUILD FAILED\n\n{build_result['stdout'][-3000:]}\n{build_result['stderr'][-1000:]}")
    
    # Find the built app
    derived_data = os.path.expanduser("~/Library/Developer/Xcode/DerivedData")
    app_pattern = os.path.join(derived_data, "**", f"*.app")
    apps = sorted(glob.glob(app_pattern, recursive=True), key=os.path.getmtime, reverse=True)
    
    if not apps:
        return text_result("Build succeeded but no .app found to run")
    
    # Use simctl to install and launch
    sim_result = run_cmd([XCRUN, "simctl", "list", "devices", "available", "--json"], timeout=15)
    boot_result = run_cmd([XCRUN, "simctl", "boot", "booted"], timeout=10)
    install_result = run_cmd([XCRUN, "simctl", "install", "booted", apps[0]], timeout=30)
    
    # Get bundle ID from app
    plist_result = run_cmd(["/usr/libexec/PlistBuddy", "-c", "Print :CFBundleIdentifier", os.path.join(apps[0], "Info.plist")], timeout=5)
    bundle_id = plist_result["stdout"].strip() if plist_result["success"] else None
    
    launch_result = None
    if bundle_id:
        launch_result = run_cmd([XCRUN, "simctl", "launch", "booted", bundle_id], timeout=15)
    
    output = f"BUILD: OK\nINSTALL: {'OK' if install_result['success'] else 'FAILED'}\n"
    if launch_result:
        output += f"LAUNCH: {'OK' if launch_result['success'] else 'FAILED'}\n"
    output += f"\nApp: {apps[0]}"
    if bundle_id:
        output += f"\nBundle ID: {bundle_id}"
    return text_result(output)

def handle_xcode_list_simulators(args: dict) -> dict:
    result = run_cmd([XCRUN, "simctl", "list", "devices", "available", "--json"], timeout=15)
    if not result["success"]:
        return error_result(result["stderr"])
    
    try:
        data = json.loads(result["stdout"])
        lines = []
        for runtime, devices in data.get("devices", {}).items():
            if args.get("runtime") and args["runtime"] not in runtime:
                continue
            for dev in devices:
                status = "booted" if dev.get("state") == "Booted" else "shutdown"
                lines.append(f"{dev['name']} ({dev['udid']}) [{status}] — {runtime}")
        return text_result("\n".join(lines) if lines else "No simulators found")
    except json.JSONDecodeError:
        return text_result(result["stdout"])

def handle_xcode_boot_simulator(args: dict) -> dict:
    device = args["device"]
    result = run_cmd([XCRUN, "simctl", "boot", device], timeout=30)
    if result["success"]:
        return text_result(f"Simulator '{device}' booted successfully")
    return error_result(result["stderr"])

def handle_xcode_read_file(args: dict) -> dict:
    path = args["path"]
    try:
        with open(path, "r") as f:
            content = f.read()
        return text_result(content)
    except Exception as e:
        return error_result(str(e))

def handle_xcode_write_file(args: dict) -> dict:
    path = args["path"]
    content = args["content"]
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True) if os.path.dirname(path) else None
        with open(path, "w") as f:
            f.write(content)
        return text_result(f"Written {len(content)} bytes to {path}")
    except Exception as e:
        return error_result(str(e))

def handle_xcode_grep(args: dict) -> dict:
    pattern = args["pattern"]
    path = args.get("path", os.getcwd())
    file_glob = args.get("file_glob", "*")
    max_results = args.get("max_results", 50)
    
    try:
        regex = re.compile(pattern)
    except re.error as e:
        return error_result(f"Invalid regex: {e}")
    
    matches = []
    search_pattern = os.path.join(path, "**", file_glob) if args.get("recursive", True) else os.path.join(path, file_glob)
    
    for filepath in glob.glob(search_pattern, recursive=True):
        if os.path.isfile(filepath):
            try:
                with open(filepath, "r", errors="ignore") as f:
                    for i, line in enumerate(f, 1):
                        if regex.search(line):
                            matches.append(f"{filepath}:{i}: {line.rstrip()}")
                            if len(matches) >= max_results:
                                break
            except Exception:
                pass
        if len(matches) >= max_results:
            break
    
    return text_result("\n".join(matches) if matches else f"No matches for '{pattern}'")

def handle_xcode_list_files(args: dict) -> dict:
    path = args.get("path", os.getcwd())
    pattern = args.get("pattern", "*")
    recursive = args.get("recursive", False)
    
    search = os.path.join(path, "**", pattern) if recursive else os.path.join(path, pattern)
    files = sorted(glob.glob(search, recursive=recursive))
    files = [f for f in files if os.path.isfile(f)]
    
    if not files:
        return text_result(f"No files found in {path}")
    return text_result("\n".join(files))

def handle_xcode_project_info(args: dict) -> dict:
    project = args["project"]
    pbxproj = os.path.join(project, "project.pbxproj")
    if not os.path.exists(pbxproj):
        return error_result(f"project.pbxproj not found in {project}")
    
    result = run_cmd([XCODEBUILD, "-list", "-project" if project.endswith(".xcodeproj") else "-workspace", project], timeout=15)
    if not result["success"]:
        return error_result(result["stderr"])
    
    # Also get build settings summary
    scheme = auto_detect_scheme(project)
    info = f"Project: {project}\n"
    if scheme:
        info += f"Default Scheme: {scheme}\n"
    info += f"\n{result['stdout']}"
    return text_result(info)

# ── Dispatch ────────────────────────────────────────────────────────────────

HANDLERS = {
    "xcode_status": handle_xcode_status,
    "xcode_list_projects": handle_xcode_list_projects,
    "xcode_list_schemes": handle_xcode_list_schemes,
    "xcode_list_targets": handle_xcode_list_targets,
    "xcode_build": handle_xcode_build,
    "xcode_test": handle_xcode_test,
    "xcode_clean": handle_xcode_clean,
    "xcode_run": handle_xcode_run,
    "xcode_list_simulators": handle_xcode_list_simulators,
    "xcode_boot_simulator": handle_xcode_boot_simulator,
    "xcode_read_file": handle_xcode_read_file,
    "xcode_write_file": handle_xcode_write_file,
    "xcode_grep": handle_xcode_grep,
    "xcode_list_files": handle_xcode_list_files,
    "xcode_project_info": handle_xcode_project_info,
}

# ── Main Loop ───────────────────────────────────────────────────────────────

def main():
    # Send initialize response
    init_msg = read_message()
    if not init_msg or init_msg.get("method") != "initialize":
        sys.exit(1)
    
    send_message({
        "jsonrpc": "2.0",
        "id": init_msg["id"],
        "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "xcode-mcp", "version": "1.0.0"},
        },
    })
    
    # Send initialized notification
    send_message({"jsonrpc": "2.0", "method": "notifications/initialized"})
    
    # Send tools list
    tools_msg = read_message()
    if tools_msg and tools_msg.get("method") == "tools/list":
        send_message({
            "jsonrpc": "2.0",
            "id": tools_msg["id"],
            "result": {"tools": TOOLS},
        })
    
    # Main request loop
    while True:
        msg = read_message()
        if msg is None:
            break
        
        method = msg.get("method", "")
        msg_id = msg.get("id")
        
        if method == "tools/call":
            tool_name = msg.get("params", {}).get("name", "")
            tool_args = msg.get("params", {}).get("arguments", {})
            
            handler = HANDLERS.get(tool_name)
            if handler:
                result = handler(tool_args)
            else:
                result = error_result(f"Unknown tool: {tool_name}")
            
            send_message({"jsonrpc": "2.0", "id": msg_id, "result": result})
        
        elif method == "tools/list":
            send_message({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}})
        
        elif method == "ping":
            send_message({"jsonrpc": "2.0", "id": msg_id, "result": {}})
        
        else:
            send_message({"jsonrpc": "2.0", "id": msg_id, "result": error_result(f"Unknown method: {method}")})

if __name__ == "__main__":
    main()
