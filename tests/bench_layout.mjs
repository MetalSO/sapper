import {readFileSync} from "node:fs";
import vm from "node:vm";
import assert from "node:assert/strict";

const html = readFileSync(new URL("../lib/view_template.html", import.meta.url), "utf8");
const layout = vm.runInNewContext(html.slice(html.indexOf("function layout("),
  html.indexOf("function factKind(")) + "\nlayout", {Math, Object});
const facts = Array.from({length:2000}, (_, i) => ({id:"f"+i}));
const intents = facts.slice(1).map((f,i) => ({from:[facts[i].id], to:f.id}));
for (const order of ["forward","reverse"]) {
  if (order === "reverse") intents.reverse();
  const times = [];
  for (let i=0; i<6; i++) {
    const start = performance.now();
    const result = layout({facts, intents});
    if (i) times.push(performance.now()-start);
    assert.equal(result.rank.f1999,1999);
  }
  console.log(order, times.sort((a,b)=>a-b)[2].toFixed(2), "ms");
}
