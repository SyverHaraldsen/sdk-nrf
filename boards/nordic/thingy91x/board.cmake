# Copyright (c) 2024 Nordic Semiconductor
# SPDX-License-Identifier: LicenseRef-Nordic-5-Clause

if(CONFIG_BOARD_THINGY91X_NRF9151 OR CONFIG_BOARD_THINGY91X_NRF9151_NS)
  board_runner_args(nrfjprog)
  board_runner_args(nrfutil "--nrf-family=NRF91")
  board_runner_args(jlink "--device=nRF9151_xxCA" "--speed=4000")
  board_runner_args(nrfutil-mcumgr
    "--usb-vid=0x1915"
    "--usb-pid=0x910A"
    "--vcom=0"
    "--baudrate=1000000"
    "--enter-bootloader=cmsis-dap-vendor"
    "--dap-cmd=0x8f")
elseif(CONFIG_BOARD_THINGY91X_NRF5340_CPUAPP)
  board_runner_args(nrfjprog)
  board_runner_args(nrfutil "--nrf-family=NRF53")
  board_runner_args(jlink "--device=nrf5340_xxaa_app" "--speed=4000")
  board_runner_args(nrfutil-mcumgr
    "--usb-vid=0x1915"
    "--usb-pid=0x910A"
    "--enter-bootloader=cmsis-dap-vendor"
    "--dap-cmd=0x8e")
elseif(CONFIG_BOARD_THINGY91X_NRF5340_CPUNET)
  board_runner_args(nrfjprog)
  board_runner_args(nrfutil "--nrf-family=NRF53")
  board_runner_args(jlink "--device=nrf5340_xxaa_net" "--speed=4000")
endif()

include(${ZEPHYR_BASE}/boards/common/nrfutil.board.cmake)
include(${ZEPHYR_BASE}/boards/common/nrfjprog.board.cmake)
include(${ZEPHYR_BASE}/boards/common/jlink.board.cmake)
include(${ZEPHYR_NRF_MODULE_DIR}/boards/nordic/common/nrfutil-mcumgr.board.cmake)
