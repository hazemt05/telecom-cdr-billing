-- Seed Data: Tariff Plans & 20 Sample Subscribers

INSERT INTO tariff_plans (
    plan_name, monthly_fee, voice_rate_per_min, sms_rate_per_msg, data_rate_per_mb,
    roaming_multiplier, included_voice_mins, included_sms_count, included_data_mb
) VALUES
    ('Basic Prepaid',      5.00,  0.0800, 0.0200, 0.0150, 3.50,  100,  50,  2048.00),
    ('5G Pro Postpaid',   25.00,  0.0500, 0.0100, 0.0080, 2.50,  500, 200, 20480.00),
    ('Enterprise Roamer', 60.00,  0.0300, 0.0050, 0.0050, 1.50, 2000, 500, 51200.00)
ON CONFLICT (plan_name) DO NOTHING;

INSERT INTO subscribers (msisdn, full_name, home_country, plan_id, rem_voice_mins, rem_sms_count, rem_data_mb)
SELECT
    '+20100000' || LPAD(gs::text, 4, '0') AS msisdn,
    'Subscriber ' || gs AS full_name,
    'EGY' AS home_country,
    ((gs - 1) % 3) + 1 AS plan_id,
    CASE ((gs - 1) % 3) + 1 WHEN 1 THEN 100 WHEN 2 THEN 500 ELSE 2000 END,
    CASE ((gs - 1) % 3) + 1 WHEN 1 THEN 50  WHEN 2 THEN 200 ELSE 500  END,
    CASE ((gs - 1) % 3) + 1 WHEN 1 THEN 2048.00 WHEN 2 THEN 20480.00 ELSE 51200.00 END
FROM generate_series(1, 20) AS gs
ON CONFLICT (msisdn) DO NOTHING;
