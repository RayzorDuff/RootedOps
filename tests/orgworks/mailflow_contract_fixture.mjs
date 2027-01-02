// Runs inside the disposable MailFlow container, from /app, and reads one JSON
// command from the environment. It stands in for the interactive administrator.
import bcrypt from 'bcryptjs';
import { query } from './src/services/db.js';
import { setMachinePolicy, issueMachineClient, replaceMachineCredential } from './src/services/adminMachineCredentials.js';

const input = JSON.parse(process.env.CONTRACT_INPUT);
const proof = { confirmedWith: 'password' };
const administrator = async () => (await query("SELECT * FROM users WHERE username='contract-admin'")).rows[0];
let output;
if (input.command === 'setup') {
  await query("INSERT INTO users (username,password_hash,is_admin) VALUES ('contract-admin',$1,true)",
    [bcrypt.hashSync(input.password, 4)]);
  const provider = (await query(`INSERT INTO oidc_providers (name,slug,issuer_url,client_id,client_secret,enabled)
    VALUES ('Contract','authentik',$1,'contract','unused',true) RETURNING id`, [input.issuer])).rows[0].id;
  const admin = await administrator();
  await setMachinePolicy(admin, proof, true);
  const issued = await issueMachineClient(admin, proof, {
    name: 'OrgWorks contract', expiresInDays: 1,
    scopes: ['mailboxes:create', 'mailboxes:status', 'mailboxes:rotate', 'mailboxes:revoke'],
    targets: [{ providerId: provider, subject: input.subject }],
  });
  output = { provider, client: issued.client.id, token: issued.token };
} else if (input.command === 'replace') {
  output = { token: (await replaceMachineCredential(await administrator(), proof, input.client, 1)).token };
} else {
  throw new Error('unknown command');
}
process.stdout.write('CONTRACT ' + JSON.stringify(output) + '\n', () => process.exit(0));
