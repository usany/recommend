// PM2 process file: runs the Next.js app.
//   pm2 start ecosystem.config.js
// Requires `pnpm build` first and a `.env` with GROQ_KEY in the repo root.
// The MCP server runs on Cloudflare Workers (`pnpm deploy:mcp`): set
// MCP_SERVER_URL (and MCP_TOKEN, if the Worker has one) in `.env`.
//
// ESM on purpose (package.json is "type": "module"). PM2 loads this file with
// require(), which does not unwrap `export default`, so export `apps` by name.
// Needs Node 20.19+ / 22.12+ (require of ES modules).
export const apps = [
  {
    name: 'client',
    script: 'node_modules/next/dist/bin/next',
    args: 'start',
    env: { NODE_ENV: 'production', PORT: '3000', HOSTNAME: '0.0.0.0' },
  },
]
