"""A provider-neutral, single-candidate development and human-review workflow."""

from hashlib import sha256

from aaran.tasks.orchestrator import TaskOrchestrationError


class DevelopmentWorkflow:
    """Coordinate trusted services; never run candidate code or apply changes."""

    KEY = "development_workflow_v1"

    def __init__(self, coordinator, verifier, read_patch, check_id):
        self.coordinator = coordinator
        self.manager = coordinator.task_manager
        self.verifier = verifier
        self.read_patch = read_patch
        self.check_id = check_id

    def prepare(self, objective, context, *, corrects=None):
        if corrects is not None:
            prior, previous = self._record(corrects)
            if (previous.get("corrects") or previous.get("correction_plan_id")
                    or not previous.get("receipt") or not previous.get("task_id")):
                raise TaskOrchestrationError("Only one correction is permitted per development run.")
            if self.verifier.status(previous["task_id"], self.check_id,
                                    expected_receipt=previous["receipt"]) != "failed":
                raise TaskOrchestrationError("Correction requires a current failed check.")
            objective = prior.goal
        trusted_context = dict(context)
        if corrects is not None:
            trusted_context["correction"] = {
                "prior_plan_id": corrects, "failed_check": self.check_id,
                "instruction": "Plan a fresh staged candidate satisfying the supplied acceptance policy.",
            }
        planner = self.coordinator.planning_service
        model_plan = planner.create_plan(objective, trusted_context)
        if len(model_plan.tasks) != 1 or "coding" not in model_plan.tasks[0].required_agent_capabilities:
            raise TaskOrchestrationError("The development pilot requires one coding task.")
        # Preserve the trusted scope rather than accepting model-supplied context.
        normalized = model_plan.to_dict(include_id=False)
        normalized["relevant_context"] = trusted_context
        saved = self.coordinator.save_plan(normalized)
        saved.metadata[self.KEY] = {"corrects": corrects}
        child = self.manager.save_managed_task(saved).task_id
        if corrects is not None:
            previous["correction_plan_id"] = child
            self.manager.save_managed_task(prior)
        return child

    async def stage(self, plan_id, *, approved, timeout_seconds=90):
        _, entry = self._record(plan_id)
        if entry["corrects"] is not None:
            _, previous = self._record(entry["corrects"])
            if previous.get("correction_plan_id") != plan_id:
                raise TaskOrchestrationError("The correction is not linked to its prior plan.")
        self.coordinator.approve_plan(plan_id, approved)
        if not approved:
            return self.inspect(plan_id)
        outcome = await self.coordinator.dispatch_plan(plan_id, timeout_seconds=timeout_seconds)
        if outcome["state"] != "completed" or len(outcome["tasks"]) != 1:
            return self.inspect(plan_id)
        task_id = next(iter(outcome["tasks"].values()))["task_id"]
        receipt = self.verifier.verify(task_id, self.check_id)
        record, progress = self._record(plan_id)
        progress.update({"task_id": task_id, "receipt": receipt})
        self.manager.save_managed_task(record)
        if receipt["outcome"] == "passed" and self.verifier.status(
            task_id, self.check_id, expected_receipt=receipt
        ) == "passed":
            review = self.coordinator.review_plan(plan_id)
            if review["overall_status"] == "complete" and self.verifier.status(
                task_id, self.check_id, expected_receipt=receipt
            ) == "passed":
                record, progress = self._record(plan_id)
                progress["review_count"] = len(record.metadata["review_history"])
                self.manager.save_managed_task(record)
        return self.inspect(plan_id)

    def inspect(self, plan_id):
        record, progress = self._record(plan_id)
        task_id = progress.get("task_id")
        receipt = progress.get("receipt")
        history = record.metadata.get("review_history", [])
        verification = self.verifier.status(
            task_id, self.check_id, expected_receipt=receipt
        ) if task_id and receipt else "missing"
        ready = bool(
            verification == "passed" and record.metadata.get("plan_state") == "completed"
            and history and progress.get("review_count") == len(history)
            and history[-1].get("review", {}).get("overall_status") == "complete"
        )
        task_states = {}
        for task_id in self.coordinator.inspect_plan(plan_id)["task_ids"].values():
            task = self.manager.load_managed_task(task_id)
            task_states[task_id] = task.status.value if task is not None else "not_created"
        return {
            "plan_id": plan_id, "plan_state": record.metadata.get("plan_state"),
            "corrects": progress["corrects"], "verification": verification,
            "review": history[-1].get("review") if history else None,
            "ready_for_human_approval": ready,
            "tasks": task_states,
            "correction_plan_id": progress.get("correction_plan_id"),
        }

    def preview(self, plan_id):
        """Return the exact verified bytes for inspection, not apply authority."""
        status = self.inspect(plan_id)
        if not status["ready_for_human_approval"]:
            raise TaskOrchestrationError("There is no currently verified proposal.")
        _, progress = self._record(plan_id)
        receipt = progress["receipt"]
        data = self.read_patch(progress["task_id"], receipt["agent_id"], receipt["dispatch_id"])
        if not isinstance(data, bytes) or sha256(data).hexdigest() != receipt["patch_sha256"]:
            raise TaskOrchestrationError("The proposal changed; inspect a new verification.")
        if self.verifier.status(progress["task_id"], self.check_id, expected_receipt=receipt) != "passed":
            raise TaskOrchestrationError("Verification is no longer current.")
        return data

    def _record(self, plan_id):
        record = self.manager.load_managed_task(plan_id)
        if record is None or not isinstance(record.metadata.get(self.KEY), dict):
            raise TaskOrchestrationError("No development plan with that ID.")
        return record, record.metadata[self.KEY]
