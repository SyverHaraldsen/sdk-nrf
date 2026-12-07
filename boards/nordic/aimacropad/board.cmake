# J-Link DLL 9.8x knows nRF54LM20B directly; older DLLs only know the A part.
if(CONFIG_SOC_NRF54LM20B_CPUAPP)
  board_runner_args(jlink "--device=nRF54LM20B_M33" "--speed=4000")
endif()

# Default `west flash` updates the app over USB through the firmware loader.
# The bootloader and loader themselves are flashed once with a debugger:
#   west flash -r nrfutil
board_runner_args(nrfutil-mcumgr
  "--app-vid-pid=2fe3:0a10"
  "--loader-vid-pid=2fe3:0a11"
  "--enter-bootloader=mcumgr-reset"
  "--mtu=512")
board_set_flasher_ifnset(nrfutil-mcumgr)
board_finalize_runner_args(nrfutil-mcumgr)

include(${ZEPHYR_BASE}/boards/common/nrfutil.board.cmake)
include(${ZEPHYR_BASE}/boards/common/jlink.board.cmake)
