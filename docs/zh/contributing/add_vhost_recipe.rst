.. SPDX-License-Identifier: Apache-2.0

.. _contrib-add-vhost-recipe:

新增 vHost 与镜像配方
=====================

本指南说明如何新增客户机（vHost）模板，以及在需要新的发行版、架构或软件栈版本时，
如何新增无设备依赖的 OS 镜像配方。

何时新增 vHost 模板与镜像配方
-----------------------------

- **仅客户机硬件/启动参数不同**\ （例如架构、QEMU ``machine`` 类型、``accel``、
  ``cpu``、``guest_memory`` 或引导参数不同）：只需在 ``resources/vhosts/`` 中新增
  或调整 vHost 模板，无需新建镜像配方。
- **需要新的发行版、架构、内核或软件栈**\ （例如新的 Ubuntu/OpenRuyi 版本或新的
  ROCm/驱动栈版本）：在 ``resources/images/recipes/`` 下新增镜像配方。

1. 定义 vHost 模板
------------------

在 ``resources/vhosts/`` 中新增模板（通用模板放在 ``resources/vhosts/qemu.yaml``，
特殊主机架构/TCG 变体可放在同目录独立 YAML 中）：

.. code-block:: yaml

   templates:
     vhost-example:
       kind: qemu-vhost
       machine: q35
       accel: kvm
       cpu: host
       memory: 8G
       cpus: 4
       memory_map: true
       root_bus: virtio

- vHost 模板只描述虚拟主机形态，不绑定特定 GPU 设备或业务工作负载。
- 若目标架构的物理内存基址存在非零偏移或空洞（例如 RISC-V ``virt`` 的
  ``0x8000_0000``），在模板中显式声明 ``guest_memory``。
- 镜像标识（``image``）与内核命令行（``cmdline``）在具体机器拓扑中指定，避免为每个
  镜像复制一套 ``vhost-*-rocm`` 复合模板。

2. 创建无设备依赖的镜像配方
---------------------------

需要新增 OS 镜像时，严格创建五层目录：

.. code-block:: text

   resources/images/recipes/
     <发行版>/<发行版版本>/<架构>/<软件>/<软件版本>/

路径就是镜像标识，不要在 ``recipe.toml`` 中重复路径信息。

声明构建（``recipe.toml``）
~~~~~~~~~~~~~~~~~~~~~~~~~~~

按 :ref:`ref-vhost-recipe-toml` 编写 ``recipe.toml``\ （``schema = 2``），固定基础
镜像的 HTTPS URL 与 SHA-256，声明构建资源（``cpus``、``memory_mb``、``disk_size``、
``accelerator``）以及 ``[result]`` 导出文件（例如直接引导所需的 ``kernel`` 与版本
清单）。

跨发行版复用的公共配置任务位于 ``resources/images/tasks/``，在 ``[provision.files]``
中按需声明并通过 ``ansible.builtin.import_tasks`` 引入，构建器会自动将它们纳入输入指纹、
构建期暂存快照与 CI 变更选择。配方自有的附加配置（例如固定包清单）放在 ``files/`` 目录
并在 ``[provision.files]`` 中声明，不要跨目录引用其他配方的 ``files/``。

编写安装剧本（``provision.yml``）
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

参照 :ref:`ref-vhost-recipe-provision` 编写单个 ``provision.yml`` 完成操作系统、
内核、软件栈和通用环境配置：

- 通过 ``ansible.builtin.import_tasks`` 复用 ``resources/images/tasks/`` 下的公共任务：

  - ``serial-console.yml``：为回归串口配置 root 自动登录（默认 ``ttyS0``，可通过
    ``cosim_serial_device`` 覆盖）。
  - ``defer-drivers.yml``：按 ``cosim_deferred_drivers`` 列表写入
    ``/etc/modprobe.d/99-cosim-blacklist-<driver>.conf``，把驱动加载推迟到运行时设备
    初始化阶段（修改 initramfs 依赖时执行 ``update-initramfs``）。
  - ``disable-periodic-apt.yml``：Ubuntu/APT 发行版停用并屏蔽周期性自动更新。

- ``[result]`` 声明的导出文件由构建器在 ``provision.yml`` 完成后通过内置的
  ``resources/images/ansible/fetch-results.yml`` 自动拉回，配方剧本无需手写 ``fetch`` 步骤。
- 将软件栈环境变量和动态库路径写入 ``/etc/profile.d/cosim-*.sh`` 与
  ``/etc/ld.so.conf.d/``\ （并执行 ``ldconfig``）。

.. warning::

   OS 镜像必须保持 **设备无关**\ ：不要把具体 GPU 设备的固件、ROM、discovery 表、
   设备初始化脚本或 ``cosim-gpu-initialize.service`` 打包进镜像，也不要把全系统
   gem5 控制工具写入镜像。设备固件与驱动加载逻辑属于 ``resources/devices/`` 中的
   ``device.toml``\ （``[guest]``）与 ``initialize.sh``，由运行期按实际挂载设备注入。

3. 组合机器与回归覆盖
---------------------

1. 在 ``resources/machines/<machine>.yaml`` 中把 vHost 模板、镜像配方与目标设备组合起来：

   .. code-block:: yaml

      version: 1
      imports:
        - vhosts/qemu.yaml
        - devices/gpu/mi300x/gem5.yaml
      machines:
        - id: m0
          vhost:
            use: vhost-x86
            image: <发行版>/<发行版版本>/<架构>/<软件>/<软件版本>
            root_bus: virtio
            cmdline: "console=ttyS0 root=/dev/vda1 rw nokaslr modprobe.blacklist=amdgpu"
          devices:
            - {use: mi300x}

2. 在 ``tests/regressions/<name>.toml`` 中为新镜像添加至少一条回归配置（CI 要求
   每个镜像配方都至少被一条回归覆盖）。若 CI 需要与默认机器不同的内存/核数，可在
   ``tests/regressions/overlays/`` 下放置轻量覆写文件并通过 ``overlays = [...]`` 引用。

3. 如新增了不在既有规则下的文件，同步更新 ``MAINTAINERS.yml``。

4. 验证
-------

先运行不构建大镜像的静态检查：

.. code-block:: bash

   just check-guest-image <配方标识>
   just check-topology resources/machines/<machine>.yaml
   just run-topology resources/machines/<machine>.yaml --dry-run
   just check-rust
   just test-python
   just check-maintainers
   just docs-check

仅需快速校验 Packer 与 Ansible 语法时，可运行 ``just check-image-syntax <配方标识>``
（不带参数时校验全部镜像配方，CI 的 ``Static Checks`` 也会自动执行），不启动构建虚拟机。

真实镜像构建应在 Linux KVM 主机或镜像 CI 任务中执行；``cosim run`` 本身只消费
已构建好的镜像产物并打印其哈希与构建时间，不会自动触发 Packer：

.. code-block:: bash

   just build-guest-image <配方标识>
   just run-topology resources/machines/<machine>.yaml

相关页面
--------

- 新增模拟器：:doc:`add_simulator`
- vHost 镜像配方字段参考：:ref:`ref-vhost-image-recipe`
- 已有 vHost 模板说明：:ref:`topo-vhosts`
- CI 验证流程：:doc:`ci`
- 文档规范与本地预览：:doc:`documentation`
