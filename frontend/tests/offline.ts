import net from "node:net";
import { vi, beforeEach } from "vitest";
import dgram from "node:dgram";
import dns from "node:dns";
beforeEach(() => {
  vi.spyOn(net.Socket.prototype, "connect").mockImplementation(() => {
    throw new Error("禁止联网");
  });
  for (const fn of [
    vi.spyOn(dgram.Socket.prototype, "send"),
    vi.spyOn(dns, "lookup"),
  ])
    fn.mockImplementation(() => {
      throw new Error("禁止联网");
    });
  vi.stubGlobal("fetch", () => {
    throw new Error("禁止联网");
  });
});
