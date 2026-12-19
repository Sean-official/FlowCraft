export const checkStates = {
  selected:'已选中', checked:'已勾选', unchecked:'未勾选', expanded:'已展开', collapsed:'已折叠', present:'已显示',
};
export const controlRoles = {
  listitem:'列表项', treeitem:'树形条目', menuitem:'菜单项', button:'按钮', tabitem:'标签页', checkbox:'复选框',
  radiobutton:'单选框', combobox:'下拉框', edit:'输入框', dataitem:'表格行', text:'文本',
};
export type InterfaceCheck = {label:string; state:keyof typeof checkStates; role?:keyof typeof controlRoles;
  select_if_needed?:boolean};

export function checkLabel(check?: InterfaceCheck) {
  return check && `${check.role?controlRoles[check.role]:''}「${check.label}」${checkStates[check.state]}`;
}
