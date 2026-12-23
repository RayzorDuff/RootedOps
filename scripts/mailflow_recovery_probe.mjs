// Feed to Node stdin inside the reviewed isolated MailFlow backend image.
// Imports only the native encryption utility and pg driver, never index.js,
// IMAP workers, SMTP, OAuth refresh, migrations, or mailbox-content services.
import pg from 'pg';
import {decrypt,isEncrypted} from './src/services/encryption.js';

if(process.env.ROOTEDOPS_TEST_MAILFLOW_PROBE!=='isolated-test3'
    || process.env.DATABASE_URL || process.env.DB_HOST!=='mailflow-postgres'
    || process.env.DB_NAME!=='mailflow' || process.env.DB_USER!=='mailflow'
    || !/^[a-f0-9]{64}$/i.test(process.env.ENCRYPTION_KEY||''))
  throw new Error('Explicit isolated native MailFlow recovery probe required');

const client=new pg.Client({host:process.env.DB_HOST,port:Number(process.env.DB_PORT||5432),
  database:process.env.DB_NAME,user:process.env.DB_USER,password:process.env.DB_PASSWORD,
  application_name:'rootedops-test3-readonly-recovery',connectionTimeoutMillis:5000});
let encrypted=0,plaintext=0,failures=0,negativeControl=false;
try {
  await client.connect();await client.query('BEGIN READ ONLY');
  await client.query("SET LOCAL statement_timeout='10s'");
  const identity=(await client.query("SELECT current_database() db,current_user actor,current_setting('transaction_read_only') readonly")).rows[0];
  if(identity.db!=='mailflow' || identity.actor!=='mailflow' || identity.readonly!=='on')
    throw new Error('Actual MailFlow read-only database identity differs');
  for(const sql of [
    'SELECT auth_pass,smtp_auth_pass,oauth_access_token,oauth_refresh_token FROM email_accounts',
    'SELECT client_secret FROM oidc_providers',
    "SELECT app->>'clientSecret' AS secret FROM jsonb_array_elements(COALESCE((SELECT value::jsonb FROM system_settings WHERE key='google_oauth_additional_clients'), '[]'::jsonb)) app",
    "SELECT config->>'clientSecret' AS secret FROM integration_config WHERE provider='google'",
  ]) {
    for(const row of (await client.query(sql)).rows)for(const value of Object.values(row)) {
      if(value===null || value==='')continue;
      if(!isEncrypted(value)){plaintext++;continue;}
      encrypted++;
      const recovered=decrypt(value);
      if(typeof recovered!=='string' || !recovered.length){failures++;continue;}
      if(!negativeControl) {
        // Change only an in-memory ciphertext nibble. No database writes occur.
        const last=value.at(-1),changed=value.slice(0,-1)+(last==='0'?'1':'0');
        if(decrypt(changed)!==null)throw new Error('Native GCM tamper check failed');
        negativeControl=true;
      }
    }
  }
  await client.query('ROLLBACK');
  const passed=encrypted>0 && failures===0 && negativeControl && plaintext===0;
  console.log('TEST3_MAILFLOW_RECOVERY '+JSON.stringify({status:passed?'passed':'pending',
    encrypted_values_verified:encrypted-failures,decryption_failures:failures,
    legacy_plaintext_values:plaintext,tamper_rejected:negativeControl,transaction_read_only:true,
    mailbox_provider_contacted:false,mailbox_content_read:false,
    scope:'Native stored-credential decryption only; application authentication and mailbox authorization remain separate'}));
  if(!passed)process.exitCode=2;
} catch(error) {
  console.error('TEST3_MAILFLOW_PROBE_FAILED: native read-only recovery check failed; preserve private evidence');
  process.exitCode=1;
} finally {await client.end();}
