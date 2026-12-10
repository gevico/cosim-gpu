.. SPDX-License-Identifier: Apache-2.0

.. _gs-install:

安装与构建
==========

选择机器配置后，构建其 vHost、设备模拟器和客户机镜像。
Host 依赖见 :doc:`platforms/linux` 与 :doc:`platforms/container`。

源码与子模块
------------

.. code-block:: bash

   git clone https://github.com/gevico/cosim-gpu.git
   cd cosim-gpu

构建命令仅初始化所选资源引用的源码模块。需要完整初始化时，可显式执行
``git submodule update --init``，初始化所有已声明的模拟器与镜像源码依赖。

选择构建环境
------------

模拟器与 Rust 构建统一经过 ``scripts/host/dev.sh``。Linux 默认在 Host 执行，
其他系统默认在临时开发容器中执行。

.. code-block:: bash

   just dev-image
   export COSIM_ENV=container

原生构建使用 ``COSIM_ENV=host``。容器内容与挂载见 :doc:`platforms/container`。
客户机镜像构建还需要 Host 提供所选镜像配方要求的设施。

构建完整系统
------------

.. code-block:: bash

   just build-all

在终端中，该命令从模拟器配方发现后端选项，再询问机器配置。
机器决定具体设备、客户机镜像和可执行目标。多个设备使用同一模拟器时共享构建，
vHost 与 QEMU 设备模型也共享 QEMU 构建。

显式选择适用于非交互环境，也可先查看计划：

.. code-block:: bash

   just build-all --machine resources/machines/ubuntu-mi455x.yaml --dry-run
   just build-all --machine resources/machines/ubuntu-mi455x.yaml
   just build-all --machine resources/machines/single-gpu.yaml

重复 ``--machine`` 可组合多个配置。还可以在机器参数前用 ``gem5 rocjitsu``
等后端名约束设备选择，但仅指定后端并不能唯一决定客户机镜像。
计划构建 Rust 启动器、所选模拟器与镜像；工作负载在执行测试时由测试配方编译。

分步构建
--------

.. code-block:: bash

   just build-simulator gem5 1
   just build-simulator rocjitsu
   just build-simulator qemu 4 --target=qemu-system-riscv64
   just build-guest-image ubuntu/24.04/x86_64/rocm/7.0

``build-simulator`` 接收并行数与后端构建参数。gem5 链接内存不足时，将并行数降为 1。

QEMU 的可选目标参数选择客户机 ISA，与选择 Host/容器架构的 ``COSIM_HOST_ARCH`` 独立。
原生与所选客户机的可执行程序共享 ``build/qemu/``、``qemu-img`` 和 ``qemu-io``。
``build-all`` 从所选机器推导完整的目标集合，无需分别调用多次 QEMU 构建。

客户机产物
----------

镜像输出到 ``build/images/<recipe-id>/``。配方可以导出独立内核，也可以从磁盘中的内核引导。
应使用匹配的 bundle 与 manifest，详见 :doc:`guest_image` 和 :ref:`ref-vhost-image-recipe`。
磁盘空间和加速设施要求取决于所选配方。

验证构建
--------

.. code-block:: bash

   just export json resources/machines/ubuntu-mi455x.yaml
   just check-topology resources/machines/ubuntu-mi455x.yaml --assets
   just test-python

``export json`` 解析元数据，不读取构建产物；``check-topology --assets`` 检查所选本地输入文件。
运行配置中的测试是独立步骤，构建成功本身不能证明客户机工作负载通过。

相关页面
--------

- :doc:`guest_image`
- :doc:`first_session`
- :doc:`platforms/linux`
- :doc:`platforms/container`
- :ref:`ref-simulator-device-recipes`
