import {expect,test} from '@playwright/test';
import {nodeFacts} from '../src/workflows/purpose/nodeFacts';

const describeTable=(rules:object)=>nodeFacts({id:'internal_id',tool:'data.transform',inputs:{rules:JSON.stringify(rules)}});

test('榜单节点保留筛选门槛、主要排序、行数和并列规则',()=>{
  const facts=describeTable({
    where:[{column:'播放量',op:'gte',value:5000},{column:'点赞率',op:'is_not_null'}],
    sort:[{column:'点赞率',direction:'desc'},{column:'播放量',direction:'desc'}],limit:5,
  });
  expect(facts[0].value).toBe('播放量 ≥ 5000，点赞率 不为空');
  expect(facts[0].detail).toContain('播放量 大于或等于 5000');
  expect(facts[0].detail).toContain('点赞率 不为空');
  expect(facts[1].value).toBe('点赞率 降序 · 取前 5 行');
  expect(facts[1].detail).toContain('播放量 降序');
  expect(describeTable({distinct_by:['链接'], ratios:[{name:'点赞率',numerator:'点赞数',denominator:'播放量',unit:'percent'}]}))
    .toMatchObject([{value:'点赞数 ÷ 播放量 × 100'},{value:'按链接保留首条'}]);
  expect(describeTable({group:{by:['地区'],measures:[{name:'销售额',column:'金额',operation:'sum'}]}})[0].value)
    .toContain('金额求和');
  expect(describeTable({where:'advanced'})[0].value).toContain('核对高级规则');
});

test('网页摘要区分页面与记录，只展示网站和已配置的搜索词',()=>{
  const inputs={url:'https://example.org/results?private=hidden',query:'站内关键词',max_records:'20'};
  const pages=nodeFacts({id:'private_id',tool:'browser.collect_pages',inputs});
  expect(pages).toEqual([{label:'搜索',value:'站内关键词'},{label:'网站',value:'example.org · 最多 20 页'}]);
  expect(nodeFacts({id:'collect',tool:'browser.collect',inputs})[1].value).toBe('example.org · 最多 20 条记录');
  const file=nodeFacts({id:'export',tool:'data.export_csv',inputs:{target:'.flowcraft-artifacts/private/output.csv'}});
  expect(JSON.stringify(file)).not.toContain('private');
});
