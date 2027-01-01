"""What the stock publisher's MushroomProcess login can really do, asked as that login.

The login may execute one function, ``mp_stock_publisher`` (MushroomProcess 104). It allocates publication
revisions and records confirmations, so it is restricted but not read-only. PostgreSQL's ``has_*_privilege``
functions include rights that arrive through PUBLIC or a role membership, so those are found as well.
"""
ROLE = 'mp_stock_publisher'
FUNCTION = 'public.mp_stock_publisher(jsonb)'

ATTRIBUTES = """SELECT current_user::text, r.rolsuper OR r.rolcreatedb OR r.rolcreaterole OR r.rolreplication OR r.rolbypassrls,
 EXISTS (SELECT FROM pg_auth_members m WHERE m.member = r.oid OR m.roleid = r.oid),
 to_regprocedure(%s) IS NOT NULL AND coalesce(has_function_privilege(to_regprocedure(%s), 'EXECUTE'), false),
 has_database_privilege(current_database(), 'CREATE')
 FROM pg_roles r WHERE r.rolname = current_user"""
FUNCTIONS = """SELECT p.oid::regprocedure::text FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
 WHERE p.prosecdef AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
   AND p.prorettype NOT IN ('trigger'::regtype, 'event_trigger'::regtype)
   AND has_schema_privilege(n.oid, 'USAGE') AND has_function_privilege(p.oid, 'EXECUTE')
   AND p.oid IS DISTINCT FROM to_regprocedure(%s) ORDER BY 1"""
RELATIONS = """SELECT n.nspname || '.' || c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' AND has_schema_privilege(n.oid, 'USAGE')
   AND CASE WHEN c.relkind IN ('r','p','v','m','f') THEN
         has_table_privilege(c.oid, 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')
         OR has_any_column_privilege(c.oid, 'SELECT, INSERT, UPDATE, REFERENCES')
        WHEN c.relkind = 'S' THEN has_sequence_privilege(c.oid, 'USAGE, SELECT, UPDATE') ELSE false END ORDER BY 1"""
SCHEMAS = """SELECT nspname FROM pg_namespace WHERE nspname !~ '^pg_' AND nspname <> 'information_schema'
 AND has_schema_privilege(oid, 'CREATE') ORDER BY 1"""


def _some(rows):
    names = [row[0] for row in rows]
    return ', '.join(names[:5]) + (f' and {len(names) - 5} more' if len(names) > 5 else '')


def problems(db):
    """Reasons why this connection is not the restricted publisher. Empty when it is exactly that."""
    login, attributes, member, usable, create = db.execute(ATTRIBUTES, (FUNCTION, FUNCTION)).fetchone()
    found = []
    if login != ROLE:
        found.append(f'the login is {login}, not {ROLE}')
    if attributes:
        found.append('it has administrative role attributes')
    if member:
        found.append('it belongs to another role or has members')
    if not usable:
        found.append(f'it cannot execute {FUNCTION}')
    schemas = db.execute(SCHEMAS).fetchall()
    if create or schemas:
        found.append('it can create objects')
    functions = db.execute(FUNCTIONS, (FUNCTION,)).fetchall()
    if functions:
        found.append('it can execute other privileged functions: ' + _some(functions))
    relations = db.execute(RELATIONS).fetchall()
    if relations:
        found.append('it has direct table or sequence access: ' + _some(relations))
    return found
