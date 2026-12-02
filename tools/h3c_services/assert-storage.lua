-- No attach, detach, erase, volume creation or formatting operation occurs here.
local function read(path)
    local f=assert(io.open(path,'rb'),'missing storage evidence: '..path)
    local data=f:read('*a'); f:close(); return data
end
local function trimmed(path) return (read(path):gsub('%s+$','')) end
local command=read('/proc/cmdline')
local seen, tablearg, marker=0,nil,false
for word in command:gmatch('%S+') do
    if word=='h3c_port=persistent' then marker=true end
    if word:match('^mtdparts=') then seen=seen+1; tablearg=word end
end
assert(marker,'missing dedicated persistent boot marker')
assert(seen==1,'ambiguous mtdparts command line')
local expected=trimmed('/etc/h3c-runtime/expected-mtdparts')
if tablearg~=expected then
    local alternate=io.open('/etc/h3c-runtime/user-storage-mtdparts','rb')
    if alternate then
        local map=alternate:read('*a'):gsub('%s+$','')
        alternate:close()
        assert(tablearg==map,'not the dedicated user storage partition table')
        expected=map
    end
end
assert(tablearg==expected,'not the dedicated physical partition table')
assert(expected:find('qcom_nand.0:',1,true),'unexpected NAND controller')
local probe=read('/sys/firmware/devicetree/base/soc/qpic-nand@79b0000/nandcs@0/linux,part-probe')
assert(probe:match('^([^%z]+)')=='cmdlinepart','physical table is not authoritative')
-- Independently decode the exact kernel table to establish the rootfs offset.
local partition_string=expected:match('^mtdparts=qcom_nand%.0:(.+)$')
assert(partition_string and not partition_string:find(';',1,true),'unexpected controller tables')
local function number(s)
    local n=s:match('^(0[xX][%da-fA-F]+)$')
    if n then return assert(tonumber(n)) end
    local value,suffix=s:match('^(%d+)([kKmM]?)$')
    assert(value,'invalid MTD numeric size')
    return tonumber(value)*(suffix:lower()=='k' and 1024 or suffix:lower()=='m' and 1048576 or 1)
end
local position, root_count=0,0
for spec in partition_string:gmatch('[^,]+') do
    local span,offset,name=spec:match('^([^@%(]+)@([^%(]+)%(([^%)]+)%)r?o?$')
    if not span then span,name=spec:match('^([^%(]+)%(([^%)]+)%)r?o?$'); offset=nil end
    assert(span and name,'invalid MTD partition token')
    local size=number(span)
    if offset then position=number(offset) end
    if name=='rootfs' then
        root_count=root_count+1
        assert(position==0x900000 and size==0x2800000,'unexpected target rootfs range')
    end
    position=position+size
end
assert(root_count==1,'ambiguous rootfs')
local controller
local pipe=assert(io.popen('ls -d /sys/class/ubi/ubi[0-9]* 2>/dev/null','r'))
for path in pipe:lines() do
    local name=path:match('/(ubi%d+)$')
    if name then
        local mtd=trimmed(path..'/mtd_num')
        assert(mtd:match('^%d+$'),'invalid UBI parent')
        local base='/sys/class/mtd/mtd'..mtd
        if trimmed(base..'/name')=='rootfs' then
            assert(not controller,'ambiguous target UBI')
            assert(tonumber(trimmed(base..'/size'))==0x2800000,'unexpected rootfs size')
            assert(tonumber(trimmed(base..'/erasesize'))==0x20000,'unexpected NAND erase size')
            assert(tonumber(trimmed(base..'/writesize'))==2048,'unexpected NAND page size')
            local offset=io.open(base..'/offset','rb')
            if offset then local value=offset:read('*a'); offset:close(); assert(tonumber(value)==0x900000,'wrong physical slot') end
            controller=name
        end
    end
end
pipe:close()
assert(controller,'dedicated rootfs UBI is not attached')
local volume
pipe=assert(io.popen('ls -d /sys/class/ubi/'..controller..'_[0-9]* 2>/dev/null','r'))
for path in pipe:lines() do
    if trimmed(path..'/name')=='rootfs_data' then
        assert(not volume,'ambiguous rootfs_data')
        assert(path=='/sys/class/ubi/'..controller..'_2','unexpected rootfs_data volume ID')
        assert(tonumber(trimmed(path..'/usable_eb_size'))==126976,'unexpected UBI LEB geometry')
        local blocks=tonumber(trimmed(path..'/reserved_ebs'))
        assert(blocks and blocks>=17 and blocks<320,'rootfs_data size outside supported bounds')
        assert(trimmed(path..'/type')=='dynamic','rootfs_data must be dynamic')
        volume=path
    end
end
pipe:close()
assert(volume,'dedicated rootfs_data volume not found')
local out=assert(io.open('/tmp/h3c-persistent-ubi','wb')); out:write(controller,'\n'); out:close()
