BEGIN;
CREATE FUNCTION orgworks.has_organization_access(actor_id uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
    SELECT EXISTS (SELECT FROM administrator WHERE actor = actor_id);
$$;
REVOKE EXECUTE ON FUNCTION orgworks.has_organization_access(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION orgworks.has_organization_access(uuid) TO orgworks_gateway;
COMMIT;
