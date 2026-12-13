import {stable} from '../../shared/stable';
import type {CanvasLayout} from '../types';
import type {EditorWorkflow} from './types';
import type {V3WorkflowSpec} from '../legacy/types';

export type CanvasSnapshot<T extends EditorWorkflow=V3WorkflowSpec> = {workflow:T}&Pick<CanvasLayout,'positions'|'subflows'>;

const HISTORY_LIMIT=50;
const sameCanvas=(first:CanvasSnapshot<EditorWorkflow>,second:CanvasSnapshot<EditorWorkflow>)=>
  stable(first.positions)===stable(second.positions)&&stable(first.subflows??{})===stable(second.subflows??{})&&
  stable(first.workflow)===stable(second.workflow);

/** Session-local graph history. Viewport and run state belong to the current canvas. */
export class CanvasHistory<T extends EditorWorkflow=V3WorkflowSpec> {
  private past:CanvasSnapshot<T>[]=[];
  private future:CanvasSnapshot<T>[]=[];
  private group:{key:string;before:CanvasSnapshot<T>;changed:boolean}|null=null;

  get canUndo(){return !!this.group?.changed||this.past.length>0;}
  get canRedo(){return !this.group?.changed&&this.future.length>0;}

  private remember(snapshot:CanvasSnapshot<T>){
    this.past.push(snapshot);
    if(this.past.length>HISTORY_LIMIT)this.past.shift();
  }

  record(before:CanvasSnapshot<T>,after:CanvasSnapshot<T>,group?:string){
    if(this.group&&this.group.key!==group)this.finishGroup();
    if(sameCanvas(before,after))return false;
    if(!group){
      this.future=[];
      this.remember(structuredClone(before));
    }
    else if(this.group)this.group.changed=!sameCanvas(this.group.before,after);
    else this.group={key:group,before:structuredClone(before),changed:true};
    return true;
  }

  finishGroup(){
    if(this.group?.changed){
      this.future=[];
      this.remember(this.group.before);
    }
    this.group=null;
  }

  undo(current:CanvasSnapshot<T>){
    this.finishGroup();
    const previous=this.past.pop();
    if(previous)this.future.push(structuredClone(current));
    return previous;
  }

  redo(current:CanvasSnapshot<T>){
    this.finishGroup();
    const next=this.future.pop();
    if(next)this.remember(structuredClone(current));
    return next;
  }

  rename(current:CanvasSnapshot<T>){
    this.finishGroup();
    const renameStack=(stack:CanvasSnapshot<T>[])=>{
      const renamed:CanvasSnapshot<T>[]=[];
      let last=current;
      for(let index=stack.length-1;index>=0;index--){
        const snapshot=stack[index];
        const next={...snapshot,workflow:{...snapshot.workflow,name:current.workflow.name}};
        if(sameCanvas(last,next))continue;
        renamed.push(next);
        last=next;
      }
      return renamed.reverse();
    };
    this.past=renameStack(this.past);
    this.future=renameStack(this.future);
  }
}
