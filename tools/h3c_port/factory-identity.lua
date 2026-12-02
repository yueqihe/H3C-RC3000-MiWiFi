local bit = require("bit")

local function read_block(file, offset, size)
    assert(file:seek("set", offset), "Cannot seek factory partition")
    local data = file:read(size)
    assert(data and #data == size, "Incomplete factory partition read")
    return data
end

local function read_env(data)
    -- The vendor Lua treats high hexadecimal literals as signed numbers.
    local mask, polynomial = 4294967295, 3988292384
    local lookup = {}
    for index = 0, 255 do
        local remainder = index
        for _ = 1, 8 do
            local low_bit = bit.band(remainder, 1)
            remainder = bit.rshift(remainder, 1)
            if low_bit == 1 then remainder = bit.bxor(remainder, polynomial) end
        end
        lookup[index] = remainder
    end
    local crc = mask
    for index = 5, #data do
        local low = bit.band(bit.bxor(crc, data:byte(index)), 255)
        crc = bit.bxor(bit.rshift(crc, 8), lookup[low])
    end
    local a, b, c, d = data:byte(1, 4)
    if bit.bxor(crc, mask) ~= a + b * 256 + c * 65536 + d * 16777216 then return end
    local ending = assert(data:find("\0\0", 5, true), "Missing U-Boot environment terminator")
    local fields = {}
    for entry in (data:sub(5, ending - 1) .. "\0"):gmatch("([^%z]+)%z") do
        local name, value = entry:match("^([%w_]+)=(.*)$")
        assert(name and fields[name] == nil, "Invalid or duplicate U-Boot environment key")
        fields[name] = value
    end
    return fields
end

local env = assert(io.open("/dev/mtd10ro", "rb"))
local first = read_env(read_block(env, 0, 0x40000))
local second = read_env(read_block(env, 0x40000, 0x40000))
env:close()
local fields = assert(first or second, "Invalid H3C U-Boot environment CRC")
if first and second then
    for _, name in ipairs({ "productname", "hardversion", "productconfig", "manucode", "ethaddr" }) do
        assert(first[name] == second[name], "Conflicting H3C factory identity")
    end
end
assert(fields.productname == "RC3000" and fields.hardversion == "VER.A" and
       fields.productconfig == "/etc/config/RC3000/product_RC3000.ini", "Unsupported H3C board revision")

local serial = fields.manucode
assert(serial and #serial >= 8 and #serial <= 32 and serial:match("^[A-Za-z0-9]+$"), "Invalid H3C serial number")
local mac = fields.ethaddr or ""
local octet = "(%x%x)"
local a, b, c, d, e, f = mac:match("^" .. (octet .. ":"):rep(5) .. octet .. "$")
assert(a, "Invalid H3C MAC address syntax")
local first_octet = tonumber(a, 16)
local prefix = (a .. ":" .. b .. ":" .. c):lower()
local suffix = tonumber(d .. e .. f, 16)
assert(first_octet % 2 == 0 and mac:lower() ~= "00:00:00:00:00:00" and suffix <= 0xffffff - 3,
       "Invalid H3C MAC address block")

local function mac_at(offset)
    local value = suffix + offset
    return string.format("%s:%02x:%02x:%02x", prefix,
        math.floor(value / 65536), math.floor(value / 256) % 256, value % 256)
end

local art = assert(io.open("/dev/mtd13ro", "rb"))
local erased = ("\255"):rep(0x20000)
local files = {
    { "/tmp/IPQ5018/caldata.bin", read_block(art, 0x1000, 0x20000) },
    { "/tmp/IPQ5018/qcn6122/caldata_1.bin", read_block(art, 0x26800, 0x20000) },
    { "/tmp/IPQ5018/qcn6122/caldata_2.bin", read_block(art, 0x4c000, 0x20000) },
}
art:close()
for index, entry in ipairs(files) do
    assert(entry[2]:sub(1, 4) == "\1\0\4\4" or (index == 3 and entry[2] == erased),
           "Invalid RC3000 ART calibration record " .. index)
end
for _, entry in ipairs(files) do
    if entry[2] ~= erased then
        local out = assert(io.open(entry[1], "wb"))
        assert(out:write(entry[2]))
        assert(out:close())
    end
end

local identity = assert(io.open("/tmp/rc3000-identity", "wb"))
assert(identity:write("serial=" .. serial .. "\nwan=" .. mac_at(0) .. "\nlan=" .. mac_at(1) ..
    "\ntwo=" .. mac_at(2) .. "\nfive=" .. mac_at(3) .. "\n"))
assert(identity:close())
