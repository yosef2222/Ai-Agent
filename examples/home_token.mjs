// Local Home Assistant onboarding: stdin/stdout are captured by setup_home_demo.py.
let input = '';
for await (const chunk of process.stdin) input += chunk;
const { base, access_token } = JSON.parse(input);
const token = await new Promise((resolve, reject) => {
  const ws = new WebSocket(base.replace('http:', 'ws:') + '/api/websocket');
  const timeout = setTimeout(() => { ws.close(); reject(new Error('WebSocket timeout')); }, 15000);
  ws.onerror = () => { clearTimeout(timeout); reject(new Error('WebSocket unavailable')); };
  ws.onmessage = event => {
    const data = JSON.parse(event.data);
    if (data.type === 'auth_required') ws.send(JSON.stringify({ type: 'auth', access_token }));
    if (data.type === 'auth_ok') ws.send(JSON.stringify({id: 1, type: 'auth/long_lived_access_token', client_name: 'Personal Agent Lab', lifespan: 365}));
    if (data.type === 'auth_invalid' || (data.id === 1 && !data.success)) {
      clearTimeout(timeout); ws.close(); reject(new Error('Token creation failed'));
    }
    if (data.id === 1 && data.success) { clearTimeout(timeout); ws.close(); resolve(data.result); }
  };
});
process.stdout.write(token);
