export function nextName(prefix:string,taken:string[]) {
  let index=1;
  while(taken.includes(`${prefix}_${index}`))index++;
  return `${prefix}_${index}`;
}
