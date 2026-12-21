import type { Server } from '@modelcontextprotocol/server';

export function createServer(label: string, calls: { total: number }): Server;
