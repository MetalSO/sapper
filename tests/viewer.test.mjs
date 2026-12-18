import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const html = readFileSync(new URL("../lib/view_template.html", import.meta.url), "utf8");
const script = html.split("<script>")[1].split("</script>")[0];
const graph = {project:{goal:"local"}, facts:[{id:"f1", description:"sample"}], intents:[]};

function viewer(live) {
  const elements = new Map();
  const element = () => ({
    style:{}, dataset:{}, classList:{add(){}, remove(){}, toggle(){}},
    setAttribute(k,v){ this[k]=v; }, addEventListener(k,v){ this[k]=v; },
    appendChild(){}, getBoundingClientRect(){ return {left:0,top:0,width:800,height:600}; }
  });
  function get(id) {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  }
  const context = vm.createContext({
    document: {getElementById:get, createElementNS:element},
    window:element(), calls:0, ok:true,
    fetch:async url => {
      assert.equal(url, "/graph");
      context.calls++;
      return {ok:context.ok, json:async () => graph};
    },
    setTimeout:fn => (context.tick=fn),
    clearTimeout:() => { context.tick=null; }
  });
  vm.runInContext(live
    ? script.replace("/*__POLL_URL__*/ null", '"/graph"')
    : script.replace("/*__GRAPH_JSON__*/ null", JSON.stringify(graph)), context);
  return {context, get};
}

test("snapshot stays offline, fits after zoom and escapes relationship IDs", async () => {
  const {context, get} = viewer(false);
  await new Promise(setImmediate);
  assert.equal(context.calls, 0);
  assert.equal(get("goal-text").textContent, "local");
  assert.equal(get("btn-refresh").hidden, true);
  const svg = get("svg");
  const initial = svg.viewBox;
  svg.wheel({preventDefault(){}, clientX:50, clientY:50, deltaY:-1});
  assert.notEqual(svg.viewBox, initial);
  get("btn-fit").onclick();
  assert.equal(svg.viewBox, initial);
  context.showFact(graph.facts[0], {intents:[{id:"<tag>", from:["f1"], to:"f1"}]});
  assert.equal(get("d-body").innerHTML.split("&lt;tag&gt;").length, 3);
});

test("live mode retries errors, keeps the last graph and pauses polling", async () => {
  const {context, get} = viewer(true);
  await new Promise(setImmediate);
  assert.equal(context.calls, 1);
  assert.equal(get("live-txt").textContent, "live");
  context.ok = false;
  await context.tick();
  assert.equal(get("live-txt").textContent, "error");
  assert.equal(get("goal-text").textContent, "local");
  context.ok = true;
  await context.tick();
  assert.equal(get("live-txt").textContent, "live");
  get("btn-autorefresh").onclick();
  assert.equal(context.tick, null);
  assert.equal(get("live-txt").textContent, "paused");
});

test("layout handles reverse order, joins, missing inputs and cycles", () => {
  const {context} = viewer(false);
  const facts = ["a","b","c","d","e","f"].map(id=>({id}));
  const result = context.layout({facts, intents:[
    {from:["a","b"],to:"c"}, {from:["a"],to:"b"},
    {from:["missing"],to:"d"}, {from:["e"],to:"f"}, {from:["f"],to:"e"},
    {from:["c"],to:null}
  ]});
  assert.deepEqual({...result.rank}, {a:0,b:1,c:2,d:1,e:0,f:0});
  assert.equal(result.edges.length,6);
});

test("unchanged polls skip JSON parsing and keep the graph visible", async () => {
  const {context,get} = viewer(true);
  await new Promise(setImmediate);
  context.fetch = async () => ({ok:true, headers:{get:()=>'"v1"'}, json:async()=>graph});
  await context.tick();
  let sent;
  context.fetch = async (_,options) => {
    sent = options.headers["If-None-Match"];
    return {status:304};
  };
  await context.tick();
  assert.equal(sent, '"v1"');
  assert.equal(get("live-txt").textContent,"live");
  assert.equal(get("goal-text").textContent,"local");
});
