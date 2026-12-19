--[[
    Example: Auto-start Keychron MIDI Bridge with Ableton Live
    Add this to your ~/.hammerspoon/init.lua to automatically start/stop
    the bridge when Ableton Live opens/closes.
]]

local PYTHON_VENV = "/path/to/keychron-ableton-bridge/venv/bin/python"
local BRIDGE_SCRIPT = "/path/to/keychron-ableton-bridge/bridge.py"
local ABLETON_BUNDLE_ID = "com.ableton.live"

local bridgeTask = nil
local startTimer = nil

local function isAbletonRunning()
    return hs.application.get(ABLETON_BUNDLE_ID) ~= nil
end

local function cancelPendingStart()
    if startTimer then
        startTimer:stop()
        startTimer = nil
    end
end

local function startBridge()
    cancelPendingStart()
    if not isAbletonRunning() then
        return
    end
    if not bridgeTask or not bridgeTask:isRunning() then
        bridgeTask = hs.task.new(PYTHON_VENV, function(exitCode, stdOut, stdErr)
            bridgeTask = nil
            print(string.format("[Keychron Bridge] Exited (code %s)", tostring(exitCode)))
        end, { BRIDGE_SCRIPT })
        if bridgeTask:start() then
            print("[Keychron Bridge] Started")
        else
            bridgeTask = nil
            print("[Keychron Bridge] Failed to start")
        end
    end
end

local function stopBridge()
    cancelPendingStart()
    if bridgeTask and bridgeTask:isRunning() then
        bridgeTask:terminate()
        print("[Keychron Bridge] Stop requested")
    end
end

-- Watch for Ableton Live by exact bundle ID
abletonWatcher = hs.application.watcher.new(function(applicationName, eventType, appObject)
    if not appObject or appObject:bundleID() ~= ABLETON_BUNDLE_ID then
        return
    end
    if eventType == hs.application.watcher.launched then
        -- Small delay to let Ableton fully load; guarded by cancelPendingStart + isAbletonRunning
        cancelPendingStart()
        startTimer = hs.timer.doAfter(2.0, startBridge)
    elseif eventType == hs.application.watcher.terminated then
        stopBridge()
    end
end)
abletonWatcher:start()
