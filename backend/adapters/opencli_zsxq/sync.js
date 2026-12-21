// Consume complete JSON string literals, including escaped quotes, as tokens.
// Only a genuine object key may start an ID replacement.
export function parseLossless(raw) {
  if (typeof raw !== "string") throw new TypeError("raw response text required");
  const tokens = /("(?:[\w]+_)?id"\s*:\s*)(\d+)(?=\s*[,}])|"(?:\\.|[^"\\])*"/g;
  return JSON.parse(raw.replace(tokens, (all, prefix, digits) =>
    prefix ? prefix + '"' + digits + '"' : all));
}

export async function sync(getText, group, cursor) {
  if (!/^\d+$/.test(group) || typeof group !== "string") throw Error("invalid group");
  const query = new URLSearchParams({scope: "all", count: "20"});
  if (cursor !== undefined && cursor !== null) {
    if (typeof cursor !== "string" ||
        !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:?\d\d)$/.test(cursor) ||
        !Number.isFinite(Date.parse(cursor))) throw Error("invalid cursor");
    query.set("end_time", cursor);
  }
  return parseLossless(await getText('/v2/groups/' + group + '/topics?' + query));
}

// Fetch raw text in the logged-in tab. Never read cookies or parse IDs in the page.
export async function bridge(page, path) {
  if (!/^\/v2\/(groups|files)\//.test(path)) throw Error("invalid path");
  const url = JSON.stringify("https://api.zsxq.com" + path);
  return page.evaluate(`(async () => {
    const r = await fetch(${url}, {credentials:"include", redirect:"error", cache:"no-store"});
    return r.ok ? await r.text() : JSON.stringify({status:r.status});
  })()`);
}

// One page per command. Python owns the durable cursor and throttling.
export function register(cli, getText = bridge, strategy) {
  return cli({site: "zsxq", name: "sync", access: "read", domain: "wx.zsxq.com", browser: true,
    strategy, description: "Read a single authorized topic page",
    args: [{name: "group", type: "string", required: true},
      {name: "cursor", type: "string", valueRequired: true}],
    func: (page, args) => sync(path => getText(page, path), args.group, args.cursor)});
}
