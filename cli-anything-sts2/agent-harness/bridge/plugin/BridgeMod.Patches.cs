using System.Threading.Tasks;
using HarmonyLib;
using MegaCrit.Sts2.Core.Context;
using MegaCrit.Sts2.Core.DevConsole.ConsoleCommands;
using MegaCrit.Sts2.Core.Runs;
using MegaCrit.Sts2.Core.Models.Events;
using MegaCrit.Sts2.Core.Saves;
using MegaCrit.Sts2.Core.Settings;

namespace STS2_Bridge;

/// <summary>Fixes for game code that breaks under the bridge's instant mode (the console's `instant`: FastModeType.Instant).</summary>
public static partial class BridgeMod
{
    private static void ApplyPatches()
    {
        try
        {
            new Harmony("sts2.bridge").PatchAll(typeof(BridgeMod).Assembly);
            Godot.GD.Print("[STS2 Bridge] patches applied");
        }
        catch (System.Exception ex)
        {
            Godot.GD.PrintErr($"[STS2 Bridge] patches failed: {ex}");
        }
    }

    internal static bool InstantMode => SaveManager.Instance?.PrefsSave?.FastMode == FastModeType.Instant;
}

/// <summary>
/// Punch Off's two enemies punch each other in a loop until an option is chosen (PunchOff.PunchEachOther, started by AfterEventStarted). Its waits are
/// Cmd.Wait, which in instant mode returns a finished task: the loop never yields, spins on the main thread adding a hit-spark node every pass, and the game
/// dies (it closed twice on arriving at the event). The loop is only an animation: in instant mode it is not started.
/// </summary>
[HarmonyPatch(typeof(PunchOff), "PunchEachOther")]
internal static class PunchOffNoLoopInInstantMode
{
    private static bool Prefix(ref Task __result)
    {
        if (!BridgeMod.InstantMode)
            return true;
        __result = Task.CompletedTask;
        return false;
    }
}

/// <summary>
/// A Punch Off loop already running when instant mode is switched on (the game reopened on the event, then the runner sent `instant`) would start spinning at
/// its next wait: it is cancelled the way choosing "I can take them" cancels it (its CancellationTokenSource).
/// </summary>
[HarmonyPatch(typeof(InstantConsoleCmd), nameof(InstantConsoleCmd.Process))]
internal static class StopPunchOffLoopWhenInstantTurnsOn
{
    private static void Postfix()
    {
        if (!BridgeMod.InstantMode)
            return;
        try
        {
            var runState = RunManager.Instance.DebugOnlyGetState();
            var player = runState == null ? null : LocalContext.GetMe(runState);
            if (player != null && RunManager.Instance.EventSynchronizer.GetEventForPlayer(player) is PunchOff punchOff)
                (AccessTools.Field(typeof(PunchOff), "_punchCts").GetValue(punchOff) as System.Threading.CancellationTokenSource)?.Cancel();
        }
        catch (System.Exception ex)
        {
            Godot.GD.PrintErr($"[STS2 Bridge] could not stop the Punch Off loop: {ex.Message}");
        }
    }
}
