import test from "node:test";
import assert from "node:assert/strict";
import {parseLossless, register} from "../backend/adapters/opencli_zsxq/sync.js";
import {register as file} from "../backend/adapters/opencli_zsxq/file-url.js";

function registry(commands) {
  return cmd => {
    if (cmd.access !== "read" && cmd.access !== "write") {
      throw Error(`Command ${cmd.site}/${cmd.name} must declare access: 'read' | 'write'`);
    }
    commands[cmd.name] = cmd;
    return cmd;
  };
}

test("B302 registry rejects missing and invalid access", () => {
  const commands = {};
  const cli = registry(commands);
  const stub = {site: "sample", name: "stub"};
  assert.throws(() => cli(stub), /must declare access/);
  assert.throws(() => cli({...stub, access: "admin"}), /must declare access/);
  assert.deepEqual(commands, {});
  cli({...stub, access: "write"});
  assert.equal(commands.stub.access, "write");
});

for (const [name, install] of [["sync", register], ["file-url", file]]) {
  test(`B302 ${name} is strictly read-only`, () => {
    const commands = {};
    install(registry(commands));
    assert.equal(commands[name].access, "read");
    if (name === "sync") {
      const cursor = commands.sync.args.find(arg => arg.name === "cursor");
      assert.equal(cursor.type, "string");
      assert.ok(!cursor.required);
      assert.equal(cursor.valueRequired, true);
    }
  });
}

test("TC01 raw ID tokens only", () => {
  const body = '"topic_id":22258188245121541, \\"file_id":9999, 12345678901234567';
  const raw = '{"topic_id":22258188245121541,"body":'+JSON.stringify(body)+',"n":8}';
  assert.deepEqual(parseLossless(raw), {topic_id:"22258188245121541", body, n:8});
  assert.throws(()=>parseLossless({}));
});

test("TC01 injected commands use encoded cursor and string file ID", async () => {
  const commands = {};
  const cli = registry(commands);
  const calls=[];
  const transport = async (_,path) => { calls.push(path); return '{"file_id":22258188245121541}'; };
  register(cli,transport);
  file(cli,transport);
  await commands.sync.func(null,{group:"1",cursor:"2026-12-20T05:01:01.012+0800"});
  assert.match(calls[0],/scope=all&count=20&end_time=.*%2B0800/);
  const id="22258188245121541";
  assert.equal((await commands["file-url"].func(null,{id})).file_id,id);
  assert.equal(calls[1],"/v2/files/"+id+"/download_url");
  await assert.rejects(commands["file-url"].func(null,{id:"../escape"}));
});

test("B302 ejected browser contract uses raw text and refuses malformed cursors", async () => {
  const commands = {};
  const cli = registry(commands);
  register(cli, undefined, "cookie");
  file(cli, undefined, "cookie");
  const observed = [];
  const page = {evaluate: async expression => {
    const fetch = async (url, init) => {
      observed.push(url);
      assert.equal(init.credentials, "include");
      assert.equal(init.redirect, "error");
      return {ok:true,text:async ()=>'{"succeeded":true}'};
    };
    return Function("fetch", "return " + expression)(fetch);
  }};
  const call = args => commands.sync.func(page,args);
  for (const cursor of ["x&scope=all", "2026-12-20", ""]) {
    await assert.rejects(call({group:"111", cursor}));
  }
  await call({group:"111"});
  await commands["file-url"].func(page,{id:"9"});
  assert.equal(commands.sync.strategy,"cookie");
  assert.deepEqual(observed,["https://api.zsxq.com/v2/groups/111/topics?scope=all&count=20","https://api.zsxq.com/v2/files/9/download_url"]);
});
