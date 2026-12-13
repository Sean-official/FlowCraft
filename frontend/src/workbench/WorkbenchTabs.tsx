import type {KeyboardEvent} from 'react';
import {Activity, Settings2, SlidersHorizontal} from 'lucide-react';

const PANELS = [
  {id: 'workflow', label: '工作流配置', Icon: Settings2},
  {id: 'node', label: '节点配置', Icon: SlidersHorizontal},
  {id: 'run', label: '运行', Icon: Activity},
] as const;

export type WorkbenchPanel = typeof PANELS[number]['id'];

export default function WorkbenchTabs({active, onChange}: {
  active: WorkbenchPanel;
  onChange: (panel: WorkbenchPanel) => void;
}) {
  function navigate(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const last = PANELS.length - 1;
    const keys: Record<string, number> = {ArrowLeft: index === 0 ? last : index - 1,
      ArrowRight: index === last ? 0 : index + 1, Home: 0, End: last};
    const next = Object.hasOwn(keys, event.key) ? keys[event.key] : undefined;
    if (next === undefined) return;
    event.preventDefault();
    const panel = PANELS[next].id;
    onChange(panel);
    document.getElementById(`workbench-tab-${panel}`)?.focus();
  }

  return <div className="studio-tabs" role="tablist" aria-label="流程详情">
    {PANELS.map(({id, label, Icon}, index) => <button key={id} type="button" role="tab"
      id={`workbench-tab-${id}`} aria-controls={`workbench-panel-${id}`} aria-selected={active === id}
      tabIndex={active === id ? 0 : -1} onClick={() => onChange(id)} onKeyDown={event => navigate(event, index)}>
      <Icon size={15} aria-hidden="true"/>{label}
    </button>)}
  </div>;
}
