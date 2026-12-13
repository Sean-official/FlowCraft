"""Installed trusted application hosts for the local background-task CLI."""

from importlib.metadata import entry_points
import re

from flowcraft.execution.file_policy import Conflict, Denied


GROUP = "flowcraft.background_hosts"
BUILTIN = "native-fixture"
WORKFLOW_HOST = "vscode-sandbox"
APPLICATION_HOST = "authorized-application"
ARTIFACT_APPLICATION_HOST = "authorized-artifact-application"


def _installed_hosts():
    hosts = {BUILTIN: None, WORKFLOW_HOST: None, APPLICATION_HOST: None, ARTIFACT_APPLICATION_HOST: None}
    for entry in entry_points(group=GROUP):
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", entry.name) or entry.name in hosts:
            raise Conflict("Invalid or ambiguous installed background host name")
        hosts[entry.name] = entry
    return hosts


def provider_names():
    return sorted(_installed_hosts())


def get_provider(name):
    hosts = _installed_hosts()
    if name not in hosts:
        raise Denied("Choose a registered background host")
    if name == BUILTIN:
        from flowcraft.diagnostics.winforms_host import open_fixture_host

        return open_fixture_host
    if name == WORKFLOW_HOST:
        from flowcraft.diagnostics.vscode_host import open_vscode_host
        return open_vscode_host
    if name == APPLICATION_HOST:
        from flowcraft.desktop.text_application_host import open_application_host
        return open_application_host
    if name == ARTIFACT_APPLICATION_HOST:
        from flowcraft.computer.hosts.artifact_application import open_artifact_application_host

        return open_artifact_application_host
    return hosts[name].load()
