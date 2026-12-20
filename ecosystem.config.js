// PM2 process file: runs the MCP server and the Next.js app together.
//   pm2 start ecosystem.config.js
// Requires `pnpm build` first and a `.env` with GROQ_KEY in the repo root.
//
// ESM on purpose (package.json is "type": "module"). PM2 loads this file with
// require(), which does not unwrap `export default`, so export `apps` by name.
// Needs Node 20.19+ / 22.12+ (require of ES modules).
export const apps = [
  {
    name: 'server',
    script: 'uv', // use the absolute path (`which uv`) if pm2 can't find it
    args: 'run mcp/server.py',
    interpreter: 'none',
    env: { HOST: '127.0.0.1', PORT: '3100' },
  },
  {
    name: 'client',
    script: 'node_modules/next/dist/bin/next',
    args: 'start',
    env: { NODE_ENV: 'production', PORT: '3000', HOSTNAME: '0.0.0.0' },
  },
]
