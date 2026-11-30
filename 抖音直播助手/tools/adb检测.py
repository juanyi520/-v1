import adbutils

adb = adbutils.AdbClient()
devices = adb.device_list()

print(f"✅ 当前连接设备数量：{len(devices)}")
for i, d in enumerate(devices, 1):
    model = d.prop
    print(f"{i}. SN:{d.serial} | 设备名称:{model}")



