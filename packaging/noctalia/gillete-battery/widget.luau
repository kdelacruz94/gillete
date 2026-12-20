-- Only the Gillete service talks to the mice. Multiple bars can read its cache.
local busy = false
local mice = {
    { key = "naga_v2_hyperspeed", name = "Naga V2 HyperSpeed" },
    { key = "naga_v3_pro", name = "Naga V3 Pro" },
}

-- The bar shows one reading: the mouse that most needs a charge, preferring a fresh
-- reading over a stale one. The tooltip still lists every mouse.
local function lowest(levels)
    local best, bestPercent, bestStale
    for _, mouse in ipairs(mice) do
        local data = levels and levels[mouse.key]
        local label = data and data.label or ""
        if label ~= "" then
            local percent = type(data.percent) == "number" and data.percent or tonumber(label:match("%d+"))
            local stale = data.stale == true
            if percent and (best == nil or (bestStale and not stale)
                    or (bestStale == stale and percent < bestPercent)) then
                best, bestPercent, bestStale = data, percent, stale
            end
        end
    end
    return best
end

local function render(levels)
    local best = lowest(levels)
    local color = "on_surface_variant"
    if best and best.stale ~= true then
        color = best.low and "error" or "on_surface"
    end
    local tooltip = {}
    for _, mouse in ipairs(mice) do
        local data = levels and levels[mouse.key]
        table.insert(tooltip, mouse.name .. " · " .. (data and data.detail or "Gillete service unavailable"))
    end
    local group = barWidget.isVertical() and ui.column or ui.row
    barWidget.render(group({ gap = 5, align = "center" }, {
        ui.glyph({ name = "mouse", size = 16, color = "primary" }),
        ui.label({ text = best and best.label or "–", color = color, fontWeight = "bold" }),
    }))
    barWidget.setTooltip(table.concat(tooltip, "\n") .. "\nClick to open Gillete")
end

function update()
    noctalia.setUpdateInterval(60000)
    if busy then return end
    busy = true
    local started = noctalia.runAsync("gillete battery --json", function(result)
        busy = false
        local levels
        if result.exitCode == 0 and not result.timedOut and not result.stdoutTruncated then
            levels = noctalia.json.decode(result.stdout)
        end
        render(type(levels) == "table" and levels or nil)
    end, 5000)
    if not started then
        busy = false
        render(nil)
    end
end

function onClick()
    noctalia.runAsync("gtk-launch org.gillete.Gillete")
end
