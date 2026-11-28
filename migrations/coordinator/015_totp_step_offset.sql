-- Per-operator authenticator clock offset, in 30 s TOTP steps (phone step minus server step).
-- A phone whose clock is wrong produces codes the server rejects; a bounded, password-gated resync
-- (two consecutive codes, as hardware-token resynchronisation does) records the offset instead of
-- widening the acceptance window for everyone. +-20 steps = +-10 minutes; beyond that the device
-- must be re-enrolled. Existing operators default to 0, so behaviour is unchanged until a resync.
ALTER TABLE operators ADD COLUMN IF NOT EXISTS totp_step_offset SMALLINT NOT NULL DEFAULT 0;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'operators_totp_step_offset_bounded') THEN
        ALTER TABLE operators ADD CONSTRAINT operators_totp_step_offset_bounded
            CHECK (totp_step_offset BETWEEN -20 AND 20);
    END IF;
END $$;
