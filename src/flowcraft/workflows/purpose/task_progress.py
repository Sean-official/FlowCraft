"""Project the admitted goals and delivery evidence without exposing file contents."""


def freeze_requirements(workflow, frozen, deliveries):
    from flowcraft.workflows.purpose.task_goals import task_goal_requirements
    from flowcraft.workflows.purpose.goal_contracts import describe_goal

    return [
        {"kind": "business", "label": describe_goal(goal), "check": goal["kind"],
         "step": step, "port": "path", "file": True}
        for step, checks in frozen.get("goal_checks", {}).items() for goal in checks
    ] + [
        {"kind": item.kind, "label": item.label, "step": item.source.node,
         "port": item.source.output, "file": item.file_backed}
        for item in task_goal_requirements(workflow, frozen, deliveries)
    ]


def task_progress(requirements, report, *, archive_state=None):
    """Check declared evidence. This makes no claim about unstated business goals."""
    active = report["status"] in {"RUNNING", "QUEUED", "CANCELLING", "WAITING_APPROVAL", "PAUSING", "PAUSED"}
    items = []
    review = report.get("goal_review") or {}
    for requirement in requirements:
        step, port = requirement["step"], requirement["port"]
        output = report.get("outputs", {}).get(step, {})
        complete = report["nodes"].get(step) == "SUCCEEDED"
        present = complete and port in output and output[port] is not None
        if present and requirement["file"]:
            artifact = output[port] if isinstance(output[port], dict) else output
            present = bool(artifact.get("path") and artifact.get("sha256"))
        if (requirement["kind"] == "business" and review.get("step") == step
                and requirement["check"] in review.get("kinds", (review.get("kind"),))):
            state = "NEEDS_REVIEW"
        elif not present:
            state = "PENDING" if not complete and (active or report["status"] == "NEEDS_REVIEW") else "MISSING"
        elif requirement["kind"] == "deliverable" and archive_state != "available":
            state = "PENDING" if archive_state in (None, "pending") else "UNAVAILABLE"
        else:
            state = "VERIFIED"
        item = {"kind": requirement["kind"], "label": requirement["label"], "state": state}
        if requirement["kind"] == "business":
            item["step"] = step
        items.append(item)
    count = sum(item["state"] == "VERIFIED" for item in items)
    state = ("UNDECLARED" if not items else
             "NEEDS_REVIEW" if review else
             "VERIFIED" if report["status"] == "SUCCEEDED" and count == len(items) else
             "IN_PROGRESS" if active else "NEEDS_REVIEW")
    return dict(state=state, verified=count, total=len(items), items=items)
