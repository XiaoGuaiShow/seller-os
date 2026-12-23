// 从 client 运行 node e2e/report-csv.mjs。固定完整字符串，保留 Excel 的 BOM 和换行。
import assert from "node:assert/strict";
import { createServer } from "vite";

const cases = [
  ["转义分隔符与缺省行尾", "|项目|金额\n|---|---\n| A\\|B | 123.45",
    "\r\n项目,金额\r\nA|B,123.45\r\n"],
  ["中文与格式", "# 市场 🌏\n|产品|价格|\n|---|---|\n|**露营灯**|`￥１２`|",
    "\r\n# 市场 🌏\r\n产品,价格\r\n露营灯,￥１２\r\n"],
  ["逗号与引号", '|名称|备注|\n|---|---|\n|A,B|含"引号"|',
    '\r\n名称,备注\r\n"A,B","含""引号"""\r\n'],
  ["空单元格", "|一|二|三|\n|---|---|---|\n||0||\n|a||c|",
    "\r\n一,二,三\r\n,0,\r\na,,c\r\n"],
  ["多表格", "## 甲\n|A|B|\n|---|---|\n|1|2|\n\n### 乙\n|C|\n|---|\n|3|",
    "\r\n# 甲\r\nA,B\r\n1,2\r\n\r\n# 乙\r\nC\r\n3\r\n"],
  ["纯正文", '前言\n# 总结\n*结论*\n含,引号"\n## 后续\n待核',
    '章节,内容\r\n,前言\r\n总结,"结论 含,引号"""\r\n后续,待核'],
  ["表格与广告代码块", "|指标|值|\n|---|---|\n|排名|8|\n\n```csv\nSKU,Bid\nA,1.20\n```",
    "\r\n指标,值\r\n排名,8\r\n", "SKU,Bid\r\nA,1.20"],
];

const vite = await createServer({
  configFile: false,
  optimizeDeps: { noDiscovery: true },
  server: { middlewareMode: true, hmr: false, watch: null },
});
try {
  const { markdownToCsv, extractCsvBlock } = await vite.ssrLoadModule("/src/lib/reportFormat.tsx");
  for (const [label, report, tables, block] of cases) {
    assert.equal(markdownToCsv(report), "\uFEFF" + tables, label);
    assert.equal(extractCsvBlock(report), block ? "\uFEFF" + block : "", label);
  }
  console.log(`报告 CSV 检查通过，覆盖 ${cases.length} 类输入`);
} finally {
  await vite.close();
}
