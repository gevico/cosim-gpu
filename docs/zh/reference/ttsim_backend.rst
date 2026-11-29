.. SPDX-License-Identifier: Apache-2.0

.. _ref-ttsim-backend:

Tenstorrent Wormhole 后端
================================

连接结构
--------

Wormhole 后端使用独立 QEMU ``x-remote`` 进程加载 ``libttsim.so``，
经 vfio-user 连接 vHost。设备参数位于
``resources/devices/accelerator/wormhole/qemu.yaml``；来宾镜像独立位于
``ubuntu/24.04/x86_64/ttsim/1.17.0``。机器组合见
``resources/machines/ubuntu-wormhole.yaml``。

该路径复用 ``qemu-device`` 的 socket、QMP、停止及资源回收机制。
启动包装器从工作区解析模型路径，避免会话工作目录改变时找不到共享库。

QEMU 包装层从 libttsim 读取 BAR 的预取与宽度标志。遗漏预取标志会使
Wormhole 的窗口挤占桥后的 32 位 PCI 空间，导致 SeaBIOS 在启动 Linux 前停止。
该适配仅保留模型已声明的属性，不缩小 BAR，也不改变设备访存语义。

构建与运行
----------

使用 Linux x86_64、C++20 编译器、Rust 1.95 和能够解析现有参数语法的 just。
来宾镜像构建与计算回归需要 KVM 访问权限；无权限时仅对这些命令使用 sudo。
不会修改宿主的设备 ACL 或用户组。

.. code-block:: bash

   just dev-ttsim-sources
   just build-ttsim
   just build-ttsim-qemu
   just build-cosim
   just build-ttsim-image
   just test-ttsim artifacts/ttsim/first
   just test-ttsim artifacts/ttsim/second

也可在初始化源码后使用 ``just build-all --backend ttsim``。
Ubuntu 26.04 的新版 cmocka 会对上游 libvfio-user 测试使用的旧接口发出废弃告警；
本次环境的 QEMU 构建使用
``CFLAGS=-Wno-error=deprecated-declarations just build-ttsim-qemu``。

模型构建显式使用 x86-64-v2，避免上游默认 x86-64-v3 在缺少 AVX2 的处理器上
触发 SIGILL。编译目标通过上游构建器的 ``--env`` 参数传入，普通 shell 环境变量
不会自动成为构建配置。适配补丁保存在 ``resources/device_simulators/ttsim/``；
补丁应用器拒绝覆盖不兼容的本地修改。

验证内容
--------

``just test-ttsim-transport`` 使用 TCG 和无磁盘 vHost 检查真实 vfio-user 连接。
``just test-ttsim-unit`` 检查回归判定不会接受错误数值、缺失用例或非零退出码。

完整回归从来宾打开 ``/dev/tenstorrent/0``，经官方 tt-kmd UAPI 分配和配置
NoC TLB 窗口，将 RV32 程序写入 tile (1,1)，释放 BRISC 并读取输出。
三组输入覆盖普通加法、零和 32 位回绕。它不是主机执行加法后伪装为设备结果，
也没有在来宾加载模拟器库。验收会重置该专用 tile，不应与其他设备程序并发使用。

来宾镜像包含固定 Linux 6.8.0-139 内核、对应 headers、官方驱动和编译后的算例。
它不包含 TT-Metalium/TTNN；通过本回归不能推导这些高层软件已经验证。
本回归覆盖 BRISC 指令、MMIO、NoC 与驱动访问，不构成 Tensix 张量计算或 DMA 压力测试。

证据与边界
----------

每次运行使用新会话和磁盘 overlay。输出目录保存 ``verdict.json``、
``compute.log``、``console.log``、``launcher.log``、源码补丁、提交和产物校验值，
并归档会话日志。只有数值检查与会话清理都通过才输出 PASS。
连续两次运行用于检查重复初始化和资源回收。

本实现只选择单芯片 Wormhole。未验证热复位、迁移、多芯片与 vIOMMU 组合，
也不提供周期精确性能预测。QEMU 模型来自 tenstorrent/ttsim-qemu
``aa112ebe16f9c4ef68a838fa24fec04090018a28``，保留 GPL-2.0-or-later 许可；
ttsim 与 tt-kmd 的版本由 gitlink 固定。tt-kmd UAPI 头保留 Linux-syscall-note。
