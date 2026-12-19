// PM2 process file: runs the MCP server and the Next.js app together.
//
//   pnpm install && pnpm build
//   pm2 start ecosystem.config.cjs
//
// CommonJS (.cjs) on purpose: package.json is "type": "module", and PM2 loads
// its config with require(). Next reads GROQ_KEY etc. from `.env` in the repo
// root; `cwd` below makes that work no matter where pm2 is invoked from.
const path = require('node:path')

const root = __dirname

module.exports = {
  apps: [
    {
      name: 'mcp',
      cwd: root,
      // Use the absolute path (`which uv`, e.g. ~/.local/bin/uv) via UV_BIN if
      // pm2 can't find uv on its PATH.
      script: process.env.UV_BIN || 'uv',
      args: 'run mcp/server.py',
      interpreter: 'none',
      env: { HOST: '127.0.0.1', PORT: '3100' },
      max_restarts: 10,
      restart_delay: 3000,
    },
    {
      name: 'web',
      cwd: root,
      script: path.join(root, 'node_modules/next/dist/bin/next'),
      args: 'start',
      env: {
        NODE_ENV: 'production',
        PORT: '3000',
        HOSTNAME: '0.0.0.0',
        MCP_SERVER_URL: 'http://127.0.0.1:3100/mcp',
      },
      max_restarts: 10,
      restart_delay: 3000,
    },
  ],
}
