-- Only the Gillete service talks to the mice. Multiple bars can read its cache.
local busy = false
local mice = {
    { key = "naga_v2_hyperspeed", short = "V2", name = "Naga V2 HyperSpeed" },
    { key = "naga_v3_pro", short = "V3", name = "Naga V3 Pro" },
}

local function render(levels)
    local vertical = barWidget.isVertical()
    local group = vertical and ui.column or ui.row
    local children = { ui.glyph({ name = "mouse", size = 16, color = "primary" }) }
    local tooltip = {}
    for _, mouse in ipairs(mice) do
        local data = levels and levels[mouse.key]
        local label = data and data.label or ""
        local color = "on_surface"
        if label == "" or data.stale then
            color = "on_surface_variant"
        elseif data.low then
            color = "error"
        end
        table.insert(children, group({ gap = 3, align = "center" }, {
            ui.label({ text = mouse.short, color = "on_surface_variant", fontSize = 11 }),
            ui.label({ text = label ~= "" and label or "–", color = color, fontWeight = "bold" }),
        }))
        table.insert(tooltip, mouse.name .. " · " .. (data and data.detail or "Gillete service unavailable"))
    end
    barWidget.render(group({ gap = 7, align = "center" }, children))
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
