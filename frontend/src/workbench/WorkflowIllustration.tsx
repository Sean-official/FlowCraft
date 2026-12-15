import {ChartNoAxesColumn, FileCheck2, FileText, Sparkles, Table2} from 'lucide-react';

const steps=[
  {Icon:FileText, x:48, y:35, color:'#3874db', tint:'#eaf2ff'},
  {Icon:Table2, x:86, y:102, color:'#0b9478', tint:'#dcf8f1'},
  {Icon:ChartNoAxesColumn, x:306, y:34, color:'#7853de', tint:'#f0eaff'},
  {Icon:FileCheck2, x:350, y:100, color:'#d47a1b', tint:'#fff1db'},
];

/** Decorative input, planning and output icons. No interactive or executable steps. */
export default function WorkflowIllustration(){
  return <svg className="workflow-illustration" viewBox="0 0 400 138" aria-hidden="true" focusable="false">
    <defs>
      <linearGradient id="planning-tile" x1="0" y1="0" x2=".85" y2="1">
        <stop stopColor="#32d6be"/><stop offset=".52" stopColor="#0b9b92"/><stop offset="1" stopColor="#116578"/>
      </linearGradient>
      <linearGradient id="planning-links">
        <stop stopColor="#6a9cea"/><stop offset=".43" stopColor="#35b9b1"/><stop offset="1" stopColor="#a099ee"/>
      </linearGradient>
    </defs>
    <g fill="none" stroke="url(#planning-links)" strokeWidth="2" strokeLinecap="round">
      <path d="M68 35h38c26 0 22 25 46 25h22M108 102h6c22 0 16-25 40-25h20"/>
      <path d="M226 60h18c25 0 17-26 42-26M226 77h18c23 0 19 23 44 23h40"/>
    </g>
    <g fill="white" strokeWidth="2">
      <circle cx="98" cy="35" r="3.7" stroke="#79a5ea"/>
      <circle cx="302" cy="100" r="3.7" stroke="#9587eb"/>
    </g>
    {steps.map(({Icon,x,y,color,tint})=><g key={x} transform={`translate(${x} ${y})`}>
      <rect x="-22" y="-22" width="44" height="44" rx="13" fill="white" stroke="#dae3ef" className="illustration-tile"/>
      <rect x="-16" y="-16" width="32" height="32" rx="9" fill={tint}/>
      <Icon x="-10" y="-10" size={20} strokeWidth={2} color={color}/>
    </g>)}
    <g transform="translate(200 69)">
      <rect x="-39" y="-39" width="78" height="78" rx="23" transform="rotate(-12)" fill="#cbf1ee" stroke="#93dcd6"/>
      <rect x="-39" y="-39" width="78" height="78" rx="23" transform="rotate(8)" fill="white" stroke="#d1e8e7"/>
      <rect className="illustration-core" x="-35" y="-35" width="70" height="70" rx="20" fill="url(#planning-tile)"/>
      <rect x="-33" y="-33" width="66" height="66" rx="18" fill="none" stroke="#ffffff4d"/>
      <Sparkles x="-18" y="-18" size={36} color="white" fill="#ecffff" strokeWidth={1.6}/>
    </g>
    <path d="M0 -7Q0 0 7 0Q0 0 0 7Q0 0 -7 0Q0 0 0 -7" fill="#6dcfc6" transform="translate(139 15)"/>
    <path d="M0 -8Q0 0 8 0Q0 0 0 8Q0 0 -8 0Q0 0 0 -8" fill="#ab9ced" transform="translate(250 115)"/>
  </svg>;
}
