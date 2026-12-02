local file = assert(io.open("/tmp/rc3000-identity", "r"))
local addresses = {}
for line in file:lines() do
    local name, address = line:match("^(%a+)=([%x:]+)$")
    if name then addresses[name] = address end
end
file:close()
assert(addresses.wan and addresses.lan and addresses.two and addresses.five, "Missing RC3000 interface MACs")

local cursor = require("luci.model.uci").cursor()
local changed = {}
local function set(config, section, option, value)
    if cursor:get(config, section, option) ~= value then
        assert(cursor:set(config, section, option, value))
        changed[config] = true
    end
end

local devices = { eth0 = addresses.wan, eth1 = addresses.lan }
cursor:foreach("network", "device", function(section)
    local address = devices[section.name]
    if address then set("network", section[".name"], "macaddr", address) end
end)
set("network", "lan", "macaddr", addresses.lan)
for device, address in pairs({ wifi0 = addresses.two, wifi1 = addresses.five }) do
    if cursor:get("wireless", device) == "wifi-device" then
        set("wireless", device, "phy", device)
        set("wireless", device, "macaddr", address)
    end
end
for config in pairs(changed) do assert(cursor:commit(config)) end
