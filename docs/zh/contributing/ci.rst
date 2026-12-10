.. SPDX-License-Identifier: Apache-2.0

.. _contrib-ci:

CI
==

CI 与本地构建解析相同的机器、模拟器、设备、镜像和测试配方。
公共调度代码不维护镜像版本到后端名称的映射。

工作流概览
----------

.. list-table::
   :header-rows: 1

   * - 工作流
     - 职责
   * - ``ci.yml``
     - Rust、Python、会话生命周期、工作流语法、补丁及维护者检查。
   * - ``build.yml``
     - 依赖选择、共享构建环境、模拟器生产矩阵与最终回归门禁。
   * - ``image.yml``
     - 可复用的镜像准备、运行产物校验恢复及配方选择的回归。

最终门禁要求所有选中的生产任务和镜像/回归任务成功。
失败、取消或意外跳过的必需任务不能通过门禁；仅文档改动可以跳过重型构建和回归。

快速检查
--------

``ci.yml`` 包含 5 个任务：将工作流语法、补丁规范、维护者覆盖率、ShellCheck、modprobe
参数检查与全部镜像配方的 Packer/Ansible 语法检查（``just check-image-syntax``）合并为
``Static Checks``；编译并缓存一份固定版本 QEMU（``Build QEMU (x86_64)``）
供 ``Rust Topology and Runtime`` 与 ``CI helper tests`` 复用；另独立运行 ``GPU Kernel Compile``。
构建入口单元测试使用临时源码与工具夹具，不能证明真实 GPU 行为。

.. code-block:: bash

   just check-all
   just test-python
   just check-rust
   just build-workloads

本地没有 QEMU 产物时，镜像工具测试前先执行 ``just build-simulator qemu``。
真实客户机回归还需要所选模拟器、校验通过的镜像和启动器。

选择配方检查
------------

``scripts/ci/plan.py`` 跟随 Rust 解析器的 ``inspect`` 输出、模拟器配方、设备资源、
镜像显式声明的 provisioning 文件与测试配方推导依赖。
共享输入（如 ``resources/images/tasks/`` 或内置的 ``resources/images/ansible/fetch-results.yml``）
变化会选中所有使用者。
未分类的公共代码或已删除的声明触发完整门禁。手动触发时可指定一个镜像配方，
留空则检查全部镜像回归配置。

构建矩阵按模拟器去重，并合并它所需的可执行目标。例如 MI455X 机器需要 QEMU 与 rocjitsu，
不需要 gem5 或 MI300X 模型检查。多个设备共用模拟器时仍只有一个生产任务；
vHost 与设备模型所需的 QEMU 目标也会合并。

构建缓存与产物
--------------

开发环境只构建或恢复一次，单独发布；所有模拟器生产任务、镜像校验/构建与回归任务均在同一个
``COSIM_ENV=container`` 镜像身份内执行。模拟器缓存键包含源码版本、构建配方、构建实现及额外
声明输入、目标集合、公共构建命令、工作流和环境身份；目标二进制在输出目录内引用的私有 ELF
共享库会自动随运行产物打包并在恢复前校验。运行模型变化不触发模拟器重编译。
缓存复用保留原始构建源码、run 和 attempt，重新发布时记录当前运行；恢复前校验所有 payload。

镜像键包含基础镜像 URL/哈希、provisioning playbook、显式声明的输入文件与镜像构建工具。
构建器会先用支持断点续传与重试的 ``curl`` 将远程基础云镜像预下载并校验到
``build/cache/packer/base/``\ （CI 按 ``base_sha256`` 缓存），再交由 Packer 构建。
回归配置和客户机测试准备是运行输入，不使镜像构建缓存失效。
仅源码版本号或 CI run 变化，也不会使输入一致的镜像失效。
历史镜像按来源仓库和分支隔离，复用前必须通过完整 bundle 校验。

上传后的镜像发布自检在查不到匹配项时，每五秒重试一次，最多等待两分钟，
以容纳 Actions artifact 列表的可见性延迟。输入哈希与来源仓库、分支过滤规则保持一致。
其他输入或来源的隔离检查仍只查询一次；无效元数据与 API 权限错误立即失败。

开发环境、模拟器运行产物和客户机 bundle 保留两天，诊断与回归证据保留十四天。

按配方执行回归
--------------

每个镜像任务先恢复所选 vHost 工具，随后在共享开发容器内准备并校验镜像；设备模拟器生产任务
同时执行。镜像完成后再等待剩余模拟器，只恢复相应运行产物。
vHost 已使用的模拟器不会再次下载；任务执行共享会话检查，以及所选具体设备实现声明的模型检查。
命令通过 ``COSIM_DEVICE_CONTEXT`` 获得解析后的设备 JSON，在所选开发环境中执行。
检查源码在执行检查时初始化，模型检查按设备实现与配置去重。

等待器选择同一工作流 run 中匹配的生产任务（对瞬态 GitHub API 5xx 错误自动退避重试），
生产失败或取消会使其失败。
仅重跑失败任务时可以复用较早 attempt 的成功生产任务：相同起止时间标识原始执行及其不可变产物。
产物缺失或过期时，不使用无关构建代替。

``scripts/ci/run_regression.py`` 为每个已声明工作负载创建新会话。
客户机入口必须成功退出并产生配方要求的结果标记，同时检查声明的环境值与会话清理。
数值测试应声明数值校验通过标记，不能只验证进程退出。
镜像与测试留在同一个 job，避免把校验后的磁盘传到另一个托管 runner。

测试配方职责
------------

回归配置位于 ``tests/regressions/<name>.toml``，声明 ``machine``、可选的 ``overlays``
和 ``suite``；设备初始化脚本、固件、计算 ISA 与停机模式由所选设备的 ``device.toml``
与模拟器配方提供，无需写进 OS 镜像。
所引用的 ``tests/recipes/<suite>/recipe.toml`` 声明：

- ``entry``：相对测试套件目录的客户机脚本；
- ``files``：共享目录目标路径到工作区输入路径的映射；
- ``workloads``：包含 ``name``、``source``、``pass_pattern`` 的记录；
- 可选的默认 ``environment`` 与 ``unset``。

HIP 套件拥有 HIP 编译、GPU 检查和工作负载集合；目标 ISA 与编译参数由设备 ``device.toml``
的 ``[compute]`` 提供。其他厂商的套件提供自己的入口、输入和结果要求，无需 ROCm 字段或
runner 改动。vHost、具体设备与模拟器由所引用的机器配置选择。

.. code-block:: bash

   just test-regression artifacts/my-regression \
       build/images/ubuntu/24.04/x86_64/rocm/10.3 \
       ubuntu-mi455x

输出包含 provenance、每个工作负载的 manifest/日志/verdict、结果矩阵与总体 verdict。
会话元数据保留实际模型输入。构建夹具与元数据检查不能当作真实客户机 GPU 回归通过的证据。
