"""Use an existing text-model budget ledger for a project on the shared workbench."""
from datetime import datetime, timezone

from flowcraft.execution.control import BudgetExceeded
from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Denied
from flowcraft.models.gateway import ModelError, ModelFailure
from flowcraft.workflows.definition import BACKGROUND_ARTIFACT, ContentProcessInputs, NodeSpec


class ProjectModelBudget:
    def __init__(self, ledger, trial):
        self.ledger = ledger
        self.trial = trial

    def wrap(self, gateway, role):
        metered = self.ledger.gateway(self.trial, gateway, role)

        class Gateway:
            settings = gateway.settings

            def complete_json(self, prompt, **options):
                if options.get('image_data_url') or options.get('image_data_urls'):
                    raise ModelError('This project budget covers text requests', failure_code='HOLDOUT_SCOPE',
                                     diagnostic=ModelFailure('not_sent', 'request', 'HOLDOUT_SCOPE', 0))
                try:
                    return metered.complete_json(prompt, **options)
                except BudgetExceeded as error:
                    raise ModelError('Project model budget exhausted', failure_code='BUDGET_EXCEEDED',
                                     diagnostic=ModelFailure('not_sent', 'request', 'BUDGET_EXCEEDED', 0)) from error
        return Gateway()

    def status(self):
        usage = self.ledger.usage()
        local = self.ledger.usage(self.trial)
        limits = self.ledger.limits
        calls = min(limits['max_calls'] - usage['calls'], limits['trial_calls'] - local['calls'])
        tokens = min(limits['max_tokens'] - usage['charged_tokens'], limits['trial_tokens'] - local['charged_tokens'])
        return {'usage': usage, 'remaining_calls': 0 if usage['unknown'] else max(0, calls),
                'remaining_tokens': 0 if usage['unknown'] else max(0, tokens)}

    @staticmethod
    def inventory():
        return {'source': 'project_budget', 'scanned_at': datetime.now(timezone.utc).isoformat(), 'apps': []}

    @staticmethod
    def operations(operations):
        content = operations['content']
        return {**operations, 'computer': [],
                'content': {**content, 'input_kinds': [kind for kind in content['input_kinds'] if kind != 'image'],
                            'input_formats': {}},
                'restrictions': {'desktop_ui': '此项目的模型预算仅覆盖文本请求，桌面界面操作未开放。',
                                 'model_image': '此项目的模型预算仅覆盖文本、表格或 JSON；图片可在本地处理。'}}

    @staticmethod
    def admit(workflow):
        for node in workflow.spec.nodes:
            inputs = workflow.inputs[node.id]
            model_image = isinstance(inputs, ContentProcessInputs) and any(
                material.kind == 'image' for material in inputs.materials.values())
            if not isinstance(node, NodeSpec) or node.tool == BACKGROUND_ARTIFACT or model_image:
                raise tagged(Denied('Capability is outside the metered project scope'), 'HOLDOUT_SCOPE', node_id=node.id)
