import {bridge, parseLossless} from "./sync.js";

export async function fileUrl(getText, id) {
  if (typeof id !== "string" || !/^\d+$/.test(id)) throw Error("invalid file id");
  return parseLossless(await getText('/v2/files/' + id + '/download_url'));
}

export function register(cli, getText = bridge, strategy) {
  return cli({site: "zsxq", name: "file-url", access: "read", domain: "wx.zsxq.com", browser: true,
    strategy, description: "Resolve an authorized attachment for immediate download",
    args: [{name: "id", type: "string", required: true}],
    func: (page, args) => fileUrl(path => getText(page, path), args.id)});
}
