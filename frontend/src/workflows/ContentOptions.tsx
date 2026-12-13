import {CONTENT_TYPES} from './content';

export function ContentOptions(){
  return <>
    <option value="text">{CONTENT_TYPES.text}</option>
    <option value="table">{CONTENT_TYPES.table}</option>
    <option value="image">{CONTENT_TYPES.image}</option>
    <optgroup label="更多类型">
      <option value="json">{CONTENT_TYPES.json}</option>
      <option value="file">{CONTENT_TYPES.file}</option>
    </optgroup>
  </>;
}
