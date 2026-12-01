$ErrorActionPreference = "Stop"

$projectRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
Push-Location $projectRoot
try {
    if (-not (Test-Path ".env")) {
        throw "Arquivo .env não encontrado. Execute este script na pasta do projeto com o .env original."
    }

    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $backupDir = Join-Path $projectRoot "backups\$stamp"
    New-Item -ItemType Directory -Force -Path $backupDir | Out-Null

    Copy-Item ".env" (Join-Path $backupDir ".env")

    $databaseDump = Join-Path $backupDir "postgres.dump"
    $dataArchive = Join-Path $backupDir "lexia-data.tar.gz"

    Write-Host "Exportando PostgreSQL..."
    $command = "docker compose exec -T postgres pg_dump -U lexia -d lexia -F c > `"$databaseDump`""
    cmd.exe /c $command
    if ($LASTEXITCODE -ne 0) {
        throw "Falha ao exportar PostgreSQL. Backup interrompido."
    }

    Write-Host "Arquivando documentos e biblioteca em /data..."
    $pythonArchive = "import tarfile,sys; t=tarfile.open(fileobj=sys.stdout.buffer,mode='w|gz'); t.add('/data',arcname='data'); t.close()"
    $command = "docker compose exec -T lexia python -c `"$pythonArchive`" > `"$dataArchive`""
    cmd.exe /c $command
    if ($LASTEXITCODE -ne 0) {
        throw "Falha ao arquivar /data. Backup interrompido."
    }

    Write-Host ""
    Write-Host "Backup concluído: $backupDir"
    Write-Host "Contém PostgreSQL, documentos/biblioteca e .env."
    Write-Host "Guarde essa pasta em local seguro; ela contém credenciais."
}
finally {
    Pop-Location
}
