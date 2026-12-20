import {parseLossless} from "./sync.js";

export async function fileUrl(getText, id) {
  if (typeof id !== "string" || !/^\d+$/.test(id)) throw Error("invalid file id");
  return parseLossless(await getText('/v2/files/' + id + '/download_url'));
}

export function register(cli, getText) {
  return cli({site: "zsxq", name: "file-url", domain: "wx.zsxq.com", browser: true,
    args: [{name: "id", required: true}],
    func: (page, args) => fileUrl(path => getText(page, path), args.id)});
}
