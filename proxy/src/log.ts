/** The decision log (PLAN.md 5.4): one JSON object per line, in a file only its owner can read. */
import { closeSync, fstatSync, mkdirSync, openSync, writeSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';

export interface Log {
  write(event: 'session_start' | 'approval_requested' | 'call', fields: Record<string, unknown>): void;
}

/** A log on the protocol stream would corrupt it. */
function isStdout(fd: number): boolean {
  const file = fstatSync(fd);
  const stdout = fstatSync(1);
  return !file.isCharacterDevice() && file.dev === stdout.dev && file.ino === stdout.ino;
}

/**
 * Opens the log, by default under the home directory. Throws when it cannot be opened. A later
 * write failure is reported once: the call it describes has already happened or been refused.
 */
export function openLog(path: string | undefined, session: string, onError: (code: string) => void): Log {
  const file = path ?? join(homedir(), '.mcp-floodgate', 'logs', `${session}.jsonl`);
  mkdirSync(dirname(file), { recursive: true, mode: 0o700 });
  const fd = openSync(file, 'a', 0o600);
  if (isStdout(fd)) {
    closeSync(fd);
    throw Object.assign(new Error('the log cannot be stdout'), { code: 'IS_STDOUT' });
  }
  let seq = 0;
  let failed = false;
  return {
    write(event, fields) {
      const record = { v: 1, ts: new Date().toISOString(), session, seq, event, ...fields };
      seq += 1;
      try {
        const line = Buffer.from(`${JSON.stringify(record)}\n`);
        for (let written = 0; written < line.length; ) written += writeSync(fd, line, written);
      } catch (error) {
        if (failed) return;
        failed = true;
        onError((error as NodeJS.ErrnoException).code ?? 'write failed');
      }
    },
  };
}
