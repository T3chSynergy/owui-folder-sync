# Regeln für PSScriptAnalyzer (geprüft in .github/workflows/pr-checks.yml).
# Lokal: Invoke-ScriptAnalyzer -Path deploy/windows -Settings deploy/windows/PSScriptAnalyzerSettings.psd1
@{
    Severity     = @('Error', 'Warning', 'Information')
    ExcludeRules = @(
        # Die Skripte sind für die interaktive Installation gedacht; farbige
        # Konsolenausgabe ist gewollt.
        'PSAvoidUsingWriteHost',
        # -WhatIf/-Confirm werden bewusst nicht angeboten; die Skripte sind
        # idempotent und beschreiben jeden Schritt in der Ausgabe.
        'PSUseShouldProcessForStateChangingFunctions'
    )
    Rules        = @{
        PSUseCompatibleSyntax = @{
            Enable         = $true
            TargetVersions = @('5.1', '7.4')
        }
    }
}
