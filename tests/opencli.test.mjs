import test from "node:test";
import assert from "node:assert/strict";
import {parseLossless, register} from "../backend/adapters/opencli_zsxq/sync.js";
import {register as file} from "../backend/adapters/opencli_zsxq/file-url.js";

test("TC01 raw ID tokens only", () => {
  const body = '"topic_id":22258188245121541, \\"file_id":9999, 12345678901234567';
  const raw = '{"topic_id":22258188245121541,"body":'+JSON.stringify(body)+',"n":8}';
  assert.deepEqual(parseLossless(raw), {topic_id:"22258188245121541", body, n:8});
  assert.throws(()=>parseLossless({}));
});

test("TC01 injected commands use encoded cursor and string file ID", async () => {
  const commands = {};
  const cli = cmd => commands[cmd.name]=cmd.func;
  const calls=[];
  const transport = async (_,path) => { calls.push(path); return '{"file_id":22258188245121541}'; };
  register(cli,transport);
  file(cli,transport);
  await commands.sync(null,{group:"1",cursor:"2026-12-20T05:01:01.012+0800"});
  assert.match(calls[0],/scope=all&count=20&end_time=.*%2B0800/);
  const id="22258188245121541";
  assert.equal((await commands["file-url"](null,{id})).file_id,id);
  assert.equal(calls[1],"/v2/files/"+id+"/download_url");
  await assert.rejects(commands["file-url"](null,{id:"../escape"}));
});
