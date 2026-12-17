! mpi_f08_test.f90 — Exercises Fortran 2008 `use mpi_f08` profiling in TAU.
program mpi_f08_test
  use mpi_f08
  implicit none

  integer :: rank, nprocs, ierr, next_rank, prev_rank
  integer :: send_val, recv_val, bcast_val, local_sum, global_sum, expected
  type(MPI_Status) :: status

  call MPI_Init(ierr)
  call MPI_Comm_rank(MPI_COMM_WORLD, rank, ierr)
  call MPI_Comm_size(MPI_COMM_WORLD, nprocs, ierr)

  bcast_val = 0
  if (rank == 0) bcast_val = 42
  call MPI_Bcast(bcast_val, 1, MPI_INTEGER, 0, MPI_COMM_WORLD, ierr)

  next_rank = mod(rank + 1, nprocs)
  prev_rank = mod(rank + nprocs - 1, nprocs)
  send_val = rank + 10
  recv_val = -1

  call MPI_Sendrecv(send_val, 1, MPI_INTEGER, next_rank, 99, &
                    recv_val, 1, MPI_INTEGER, prev_rank, 99, &
                    MPI_COMM_WORLD, status, ierr)

  local_sum = rank + 1
  global_sum = 0
  call MPI_Allreduce(local_sum, global_sum, 1, MPI_INTEGER, MPI_SUM, MPI_COMM_WORLD, ierr)
  call MPI_Barrier(MPI_COMM_WORLD, ierr)

  expected = (nprocs * (nprocs + 1)) / 2
  if (bcast_val /= 42 .or. recv_val /= prev_rank + 10 .or. global_sum /= expected) then
    write(*, *) 'MPI_F08_FAIL rank=', rank, bcast_val, recv_val, global_sum
    call MPI_Abort(MPI_COMM_WORLD, 1, ierr)
  end if

  call MPI_Finalize(ierr)
  if (rank == 0) then
    write(*, '(A)') 'MPI_F08_OK'
  end if
end program mpi_f08_test
