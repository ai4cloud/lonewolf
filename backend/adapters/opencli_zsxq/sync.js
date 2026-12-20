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
  if (cursor) query.set("end_time", cursor);
  return parseLossless(await getText('/v2/groups/' + group + '/topics?' + query));
}

// The ejected host supplies cli and its session-backed text transport.
// One page per command. Python owns the durable cursor and throttling.
export function register(cli, getText) {
  return cli({site: "zsxq", name: "sync", domain: "wx.zsxq.com", browser: true,
    args: [{name: "group", required: true}, {name: "cursor"}],
    func: (page, args) => sync(path => getText(page, path), args.group, args.cursor)});
}
