"""Bounded Redis Lua operations; each script executes atomically on Redis."""

REDIS_CLOCK = """
local clock = redis.call('TIME')
local now_ms = tonumber(clock[1]) * 1000 + math.floor(tonumber(clock[2]) / 1000)
"""

PRUNE_FUNCTION = """
local function prune(keys, cutoff, limit)
    local stale = redis.call('ZRANGEBYSCORE', keys[2], '-inf', cutoff, 'LIMIT', 0, limit)
    if #stale > 0 then
        redis.call('ZREM', keys[1], unpack(stale))
        redis.call('ZREM', keys[2], unpack(stale))
        redis.call('HDEL', keys[3], unpack(stale))
    end
    return #stale
end
"""

# KEYS: GEO index, last-seen sorted set, exact-coordinate snapshot hash.
# ARGV: rider ID, longitude, latitude, freshness ms, prune batch, channel.
UPDATE_LOCATION = REDIS_CLOCK + PRUNE_FUNCTION + """
prune(KEYS, now_ms - tonumber(ARGV[4]), tonumber(ARGV[5]))
redis.call('GEOADD', KEYS[1], ARGV[2], ARGV[3], ARGV[1])
redis.call('ZADD', KEYS[2], now_ms, ARGV[1])
local snapshot = cjson.encode({type='rider.location', rider_id=ARGV[1],
    lat=tonumber(ARGV[3]), lng=tonumber(ARGV[2]), last_seen_ms=now_ms, online=true})
redis.call('HSET', KEYS[3], ARGV[1], snapshot)
redis.call('PUBLISH', ARGV[6], snapshot)
return snapshot
"""

# ARGV: rider ID, freshness ms, include stale snapshot (0/1).
GET_LOCATION = REDIS_CLOCK + """
local seen = redis.call('ZSCORE', KEYS[2], ARGV[1])
local raw = redis.call('HGET', KEYS[3], ARGV[1])
if not seen or not raw then return false end
local online = tonumber(seen) > now_ms - tonumber(ARGV[2])
if not online and ARGV[3] ~= '1' then return false end
local snapshot = cjson.decode(raw)
snapshot.online = online
snapshot.last_seen_ms = tonumber(seen)
return cjson.encode(snapshot)
"""

# ARGV: longitude, latitude, radius km, freshness ms, prune batch,
# maximum candidates, requested result limit.
NEARBY_RIDERS = REDIS_CLOCK + PRUNE_FUNCTION + """
local cutoff = now_ms - tonumber(ARGV[4])
prune(KEYS, cutoff, tonumber(ARGV[5]))
local rows = redis.call('GEOSEARCH', KEYS[1], 'FROMLONLAT', ARGV[1], ARGV[2],
    'BYRADIUS', ARGV[3], 'km', 'ASC', 'COUNT', ARGV[6], 'WITHDIST')
local result = {}
for _, row in ipairs(rows) do
    local seen = redis.call('ZSCORE', KEYS[2], row[1])
    if seen and tonumber(seen) > cutoff then
        local raw = redis.call('HGET', KEYS[3], row[1])
        if raw then
            local snapshot = cjson.decode(raw)
            snapshot.last_seen_ms = tonumber(seen)
            snapshot.online = true
            snapshot.distance_km = tonumber(row[2])
            result[#result + 1] = cjson.encode(snapshot)
            if #result >= tonumber(ARGV[7]) then break end
        end
    end
end
return result
"""

# Select and remove in one atomic script. A concurrent new ping is either
# applied before this freshness check or after cleanup, so it is never lost.
CLEANUP_STALE = REDIS_CLOCK + PRUNE_FUNCTION + """
return prune(KEYS, now_ms - tonumber(ARGV[1]), tonumber(ARGV[2]))
"""
