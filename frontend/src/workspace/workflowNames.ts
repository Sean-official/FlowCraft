/** Project documents retain their on-disk names, including the legacy double extension. */
const workflowSuffix=/\.workflow(?:\.json)?$/i;

export const isWorkflowFile=(name:string)=>workflowSuffix.test(name);
export const workflowTitle=(name:string)=>name.replace(workflowSuffix,'');
export const workflowFilename=(name:string)=>isWorkflowFile(name)?name:name+'.workflow';
export type ExplorerCommand={action:'root'|'collapse'|'reveal'|'browse'};
