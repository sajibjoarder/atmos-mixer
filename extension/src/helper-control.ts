// Starts, checks, stops and removes the helper program.
const HELPER = "ws://127.0.0.1:8765";
const HOST = "com.atmos_mixer.helper";

// Asks the helper a question without starting sound. False when it is not running.
export async function tellHelper(command: "ping" | "quit"): Promise<boolean> {
  const { token } = await (await fetch(chrome.runtime.getURL("config.json"))).json();
  return new Promise((resolve) => {
    const ws = new WebSocket(HELPER);
    const timer = setTimeout(() => { ws.close(); resolve(false); }, 2000);
    ws.onopen = () => ws.send(JSON.stringify({ type: "hello", token, command }));
    ws.onmessage = () => { clearTimeout(timer); resolve(true); ws.close(); };
    ws.onclose = () => { clearTimeout(timer); resolve(false); };        // no effect after an answer
  });
}

const ask = (command: string): Promise<{ ok: boolean; error?: string; problem?: string; build?: string }> =>
  chrome.runtime.sendNativeMessage(HOST, { command });

// Is the helper installed, and is it the version that this plugin contains?
export async function installed(): Promise<{ installed: boolean; outdated: boolean }> {
  try {
    const [{ build }, mine] = await Promise.all([ask("describe"), fetch(chrome.runtime.getURL("config.json")).then((r) => r.json())]);
    return { installed: true, outdated: build !== mine.build && build !== "dev" };
  } catch {
    return { installed: false, outdated: false };
  }
}

export async function uninstallHelper(): Promise<string> {
  await stopHelper();
  try {
    const r = await ask("uninstall");
    return r.ok ? "" : r.error ?? "The helper could not be removed.";
  } catch (e) {
    return e instanceof Error ? e.message : String(e);
  }
}

export type StartResult = { helper: "on" | "off" | "missing"; error: string };

export async function startHelper(): Promise<StartResult> {
  if (await tellHelper("ping")) return { helper: "on", error: "" };
  try {
    const r = await ask("start");
    if (!r.ok) return { helper: "off", error: `The helper could not start. ${r.error ?? ""}` };
  } catch (e) {
    const text = e instanceof Error ? e.message : String(e);
    // "not found" and "forbidden" both mean that setup has to be run again.
    if (/not found|forbidden/i.test(text)) return { helper: "missing", error: "" };
    return { helper: "off", error: `Chrome could not start the helper. ${text}` };
  }
  for (const end = Date.now() + 60_000; Date.now() < end;) {
    await new Promise((r) => setTimeout(r, 400));
    if (await tellHelper("ping")) return { helper: "on", error: "" };
  }
  const why = await ask("problem").then((r) => r.problem, () => "");
  return { helper: "off", error: why ? `The helper stopped: ${why}` : "The helper did not start within a minute. Details are in helper.log, in the helper folder." };
}

export async function stopHelper() {
  await tellHelper("quit");
  for (let i = 0; i < 20 && (await tellHelper("ping")); i++) await new Promise((r) => setTimeout(r, 250));
}
