.. SPDX-License-Identifier: Apache-2.0

.. _ref-version-matrix:

版本与来源记录
==============

版本由源码 gitlink 和资源配方拥有。本页指向这些权威来源，
不再维护另一份独立的版本号清单。

组件版本
--------

.. list-table::
   :header-rows: 1

   * - 组件
     - 权威来源
     - 查看方式
   * - 源码子模块
     - 顶层 gitlink；URL 见 ``.gitmodules``
     - ``git submodule status`` 与 ``git ls-tree HEAD third_party/``
   * - 模拟器构建
     - ``resources/simulators/<name>/recipe.toml`` 及其构建入口
     - ``just run-simulator-recipe <name>``
   * - 开发环境
     - ``scripts/host/Dockerfile.dev`` 与 ``dev-image``
     - 环境产物 ``manifest.json`` 与精确的 Docker 镜像 ID
   * - Rust
     - 工作区 ``rust-version`` 与开发 Dockerfile
     - 在实际构建环境内执行 ``rustc --version``
   * - Host 依赖
     - :doc:`../getting_started/requirements`
     - 在构建所用环境内检查工具

镜像与输出
----------

机器选择客户机镜像与设备实现。镜像版本和软件包固定值位于
``resources/images/recipes/<id>/``，设备身份与模型数据位于 ``resources/devices/``。
``build/images/<id>/manifest.json`` 记录实际导出文件、磁盘格式、版本与哈希。
配方可以导出独立内核，也可以使用磁盘中的内核引导。

.. code-block:: bash

   just image list
   just image inspect ubuntu/24.04/x86_64/rocm/10.3
   just run-cli inspect resources/machines/ubuntu-mi455x.yaml

模拟器产物位于 ``build.output`` 或默认的 ``build/<simulator>/<host_arch>/<config>/``。
QEMU 配方将所有所选可执行目标与镜像工具统一放在 ``build/qemu/``。

来源与校验
----------

模拟器产物记录源码、构建键、环境身份、所选目标与 payload 哈希。
复用时保留原始构建 run 和源码，同时记录当前发布。
运行模型输入不使编译缓存失效，而是随回归与会话证据记录。

镜像复用检查基础镜像、显式 provisioning 输入和工具。
客户机测试另有源码、配置来源与 verdict。
构建成功、镜像完整性和客户机工作负载正确性是独立的检查，详见 :ref:`contrib-ci`。
