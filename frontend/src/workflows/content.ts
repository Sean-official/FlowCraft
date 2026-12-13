export const CONTENT_TYPES={text:'文本',table:'表格',image:'图片',json:'结构化数据',file:'其他文件'} as const;
export type ContentKind = keyof typeof CONTENT_TYPES;

export const formats:Record<ContentKind,string[]>={
  text:['txt','md'],table:['csv','xlsx'],image:['png','jpeg','webp','gif','bmp'],json:['json'],
  file:['pdf','zip','docx','pptx','bin','txt','md','csv','xlsx','png','jpeg','webp','gif','bmp','json'],
};
