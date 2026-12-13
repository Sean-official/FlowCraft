export type OutputRef = {node: string; output: string};
export type WorkflowEdge = {source:string;target:string};
export type WorkflowDeliverable = {name:string;source:OutputRef};
type CanvasPosition = {x:number;y:number};
/** The origin is relative to the purpose card. Step positions are relative to the origin. */
export type SubflowLayout = {origin:CanvasPosition;positions:Record<string,CanvasPosition>};
export type CanvasLayout = {positions:Record<string,CanvasPosition>;viewport:(CanvasPosition&{zoom:number})|null;subflows?:Record<string,SubflowLayout>};
