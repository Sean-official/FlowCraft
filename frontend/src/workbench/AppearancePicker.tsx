import {useLayoutEffect,useState} from 'react';
import {ChevronDown,Monitor,Moon,Sun} from 'lucide-react';
import theme from '../../../config/ui-theme.json';

const key='flowcraft.appearance';
const appearances={system:'跟随系统',light:'浅色',dark:'深色'};
type Appearance=keyof typeof appearances;

function readPreference():Appearance{
  try{
    const saved=localStorage.getItem(key);
    if(saved==='dark'||saved==='light')return saved;
  }catch{ /* Storage can be restricted in a private session. */ }
  return 'system';
}

export function useAppearance(){
  const [preference,setPreference]=useState(readPreference);
  useLayoutEffect(()=>{
    const media=window.matchMedia('(prefers-color-scheme: dark)');
    const apply=()=>{
      const mode=preference==='system'?(media.matches?'dark':'light'):preference;
      const root=document.documentElement;
      root.dataset.theme=mode;
      root.style.colorScheme=mode;
      for(const [name,value] of Object.entries(theme[mode]))root.style.setProperty('--'+name,value);
    };
    apply();
    if(preference!=='system')return;
    media.addEventListener('change',apply);
    return ()=>media.removeEventListener('change',apply);
  },[preference]);
  return {preference,change:(next:Appearance)=>{
    setPreference(next);
    try{localStorage.setItem(key,next);}catch{ /* The selection still applies to this window. */ }
  }};
}

export function AppearancePicker({preference,change}:ReturnType<typeof useAppearance>){
  const Icon=preference==='system'?Monitor:preference==='light'?Sun:Moon;
  return <label className="appearance-picker" title={'界面配色 · '+appearances[preference]}>
    <Icon size={16} aria-hidden="true"/><span>{appearances[preference]}</span><ChevronDown size={13} aria-hidden="true"/>
    <select aria-label="界面配色" value={preference} onChange={event=>change(event.target.value as Appearance)}>
      {Object.entries(appearances).map(([value,label])=><option value={value} key={value}>{label}</option>)}
    </select>
  </label>;
}
