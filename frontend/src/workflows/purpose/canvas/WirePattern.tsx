import {useLayoutEffect, useRef, useState} from 'react';
import type {CanvasEdge} from './graphModel';

type Wire = {
  sourceX:number; sourceY:number; targetX:number; targetY:number;
  data:CanvasEdge['data']; stroke?:string; insert:boolean; centerX?:number; path:string;
};

// Each character tracks the same path as the React Flow edge, including the
// bends. Only measure when the route changes. CSS advances the glyphs between
// status updates, without a frame loop or a React render for every tick.
function MovingWire({path,order,stroke}:{path:string;order:boolean;stroke?:string}){
  const track=useRef<SVGPathElement>(null);
  const [length,setLength]=useState(0);
  useLayoutEffect(()=>{setLength(track.current?.getTotalLength()??0);},[path]);
  const symbols=order?'>>>':'10101';
  const groups=Math.min(14,Math.round(length/(order?68:84))||1);
  const spacing=Math.min(9,length/(groups*(symbols.length+1)));
  const speed=56; // canvas pixels per second, independent of the step duration
  const period=length/speed;
  return <g className="wire-motion" data-wire-motion={order?'order':'data'} aria-hidden="true"
    pointerEvents="none" style={{color:stroke}}>
    <path ref={track} d={path} fill="none" stroke="none"/>
    {length>0&&Array.from({length:groups*symbols.length},(_,index)=>{
      const letter=index%symbols.length;
      const distance=(Math.floor(index/symbols.length)+.5)*length/groups+(letter-(symbols.length-1)/2)*spacing;
      return <g className="wire-glyph" key={index} style={{offsetPath:`path("${path}")`,
        animationDuration:period+'s',animationDelay:-distance/speed+'s'}}>
        {order?<path d="M-3 -5l5 5-5 5" fill="none" stroke="currentColor" strokeWidth="2.5"
          strokeLinecap="round" strokeLinejoin="round"/>:
          <text y="4.5" textAnchor="middle" fill="currentColor">{symbols[letter]}</text>}
      </g>;
    })}
  </g>;
}

export function WirePattern(props:Wire){
  return <>
    {props.data?.flowing&&<MovingWire path={props.path} order={props.data.type==='order'} stroke={props.stroke}/>}
    <StaticWire {...props}/>
  </>;
}

// Draw on the straight run of a stepped wire. Never stretch text around bends
// or across a port. The base stroke preserves continuity at overview scale.
function StaticWire({sourceX,sourceY,targetX,targetY,data,stroke,insert,centerX}:Wire){
  const order=data?.type==='order';
  const dx=targetX-sourceX,dy=targetY-sourceY;
  const via=data?.viaY;
  const straight=Math.abs(dy)<8;
  const bypass=via!==undefined&&!data?.boundary;
  const vertical=!bypass&&(via!==undefined||!straight);
  if(data?.problem||data?.diff==='removed'||dx<48||(!straight&&via===undefined&&Math.abs(dy)<95))return null;
  const x=bypass?(sourceX+targetX)/2:via!==undefined?sourceX+20:centerX??(sourceX+targetX)/2;
  const y=bypass?via:via!==undefined?sourceY+38:(sourceY+targetY)/2+(order&&vertical&&insert?-32*Math.sign(dy):0);
  const angle=vertical?(via!==undefined||dy>0?90:-90):0;
  const span=bypass?dx-86:dx;
  const count=vertical?1:Math.max(1,Math.floor((span-12)/(order?44:62)));
  const copies=Math.min(count,14);
  return <g className="wire-pattern" data-wire={order?'order':'data'} aria-hidden="true" pointerEvents="none"
    transform={`translate(${x} ${y}) rotate(${angle})`} style={{color:stroke}}>
    {Array.from({length:copies},(_,i)=><g key={i} transform={`translate(${((i+.5)/copies-.5)*span} 0)`}>
      {order?<path d="M-11 -5l5 5-5 5 M-3 -5l5 5-5 5 M5 -5l5 5-5 5" fill="none"
        stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round"/>:
        <text y="4" textAnchor="middle" fill="currentColor">10101</text>}
    </g>)}
  </g>;
}

export function bypassPath(sx:number,sy:number,tx:number,ty:number,bottom:number,order:boolean){
  const left=sx+(order?32:20),right=tx-(order?20:32);
  return `M ${sx} ${sy} H ${left-9} q 9 0 9 9 V ${bottom-9} q 0 9 9 9 H ${right-9} q 9 0 9 -9 V ${ty+9} q 0 -9 9 -9 H ${tx}`;
}
