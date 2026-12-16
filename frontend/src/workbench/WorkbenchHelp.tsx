import {useRef} from 'react';
import {CircleHelp,X} from 'lucide-react';

const topics=[
  ['怎样从文件开始？','选择「从文件开始」，或把项目中的素材拖到画布。点击「添加节点」选择下一步。点「开始」查看材料，带 10101 的实线传递数据，带 >>> 的虚线表示先后顺序。'],
  ['如何选择要交付的结果？','将文件输出拖到「结束」，或点「结束」选择结果。高亮连线标出交付来源。运行成功后到这里查看本次成果。'],
  ['AI 生成初稿后会直接执行吗？','不会。先预览初稿，选择「修改要求」或「采用建议」。采用后仍可编辑。生成计划可能产生模型费用，请勿在描述中填写密码或密钥。'],
  ['查看计划和执行有什么区别？','「查看计划」会自动检查配置，列出步骤、保存位置和所需权限。只想检查时可直接关闭。「执行」会尝试启动任务，需要授权时会请你确认。'],
  ['如何让工作流操作应用？','在「添加节点」中搜索「操作应用界面」，选择应用并核对授权。要单独试用桌面工作流，请打开「更多操作」中的「实验功能」。'],
  ['怎样在保存文件之前停下来？','在「查看计划」中勾选「执行此步前暂停」，也可以一次选中所有列出保存位置的步骤。运行中点「暂停运行」，系统会等当前步骤结束。'],
  ['如何修改后继续？','在「已暂停」状态点「编辑计划」，修改后检查哪些结果会保留、哪些步骤要重算，再点「按新计划继续」。计划修改仅用于本次运行。取消运行后无法继续。'],
  ['遇到“结果未知”该怎么办？','先检查目标文件或应用，确认上次操作是否已经生效。保留运行记录。确认前不要重试，也不要新开任务重复提交。'],
  ['工作流和结果保存在哪里？','工作流会自动保存到项目中的 .workflow 文件。已有的 .workflow.json 文件沿用原名。要保存另一份，用「更多操作」中的「另存为」。运行完成后点「查看结果」，可以找到交付文件和步骤结果。'],
  ['怎样专注查看流程？','点「聚焦画布」收起两侧的面板。选择一个节点，在下方查看它的输入来源和输出去向。需要修改参数时点「配置节点」。按 Esc 恢复原布局。'],
  ['有哪些快捷操作？','在目录里用方向键导航，按 Enter 打开工作流，F2 重命名。拖动目录边缘调整宽度，双击还原。编辑画布时按 Ctrl+Z 撤销，Ctrl+Y 重做。'],
] as const;

export default function WorkbenchHelp(){
  const ref=useRef<HTMLDialogElement>(null);
  return <>
    <button className="icon-button" type="button" aria-haspopup="dialog" aria-label="使用帮助"
      title="使用帮助" onClick={()=>ref.current?.showModal()}><CircleHelp size={18}/></button>
    <dialog ref={ref} className="studio-layer-dialog workbench-help" aria-labelledby="guide-heading">
      <header><h2 id="guide-heading">工作流使用帮助</h2>
        <button type="button" className="icon-button" aria-label="关闭使用帮助" onClick={()=>ref.current?.close()}><X size={18}/></button>
      </header>
      <div className="studio-layer-body">
        {topics.map(([question,answer])=><details key={question}>
          <summary>{question}</summary><p>{answer}</p>
        </details>)}
      </div>
    </dialog>
  </>;
}
